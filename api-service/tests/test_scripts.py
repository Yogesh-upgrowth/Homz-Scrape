"""The write-capable scripts: dry-run default, --apply gate, idempotent backfill, tag building."""

import copy
import os
import subprocess
import sys
from pathlib import Path

import mongomock
import pytest

import feedfixtures as FX
from app.indexes import INDEXES
from app.readonly import ReadOnlyDatabase

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import backfill_display_rank as BF  # noqa: E402
import ensure_indexes as EI  # noqa: E402
import refresh_cache as RC  # noqa: E402


def run_script(name, *args, env=None):
    e = {k: v for k, v in os.environ.items() if k != "HOMZ_ALLOW_WRITES"}
    e.update(env or {})
    return subprocess.run([sys.executable, str(ROOT / "scripts" / name), *args], capture_output=True, text=True, env=e)


@pytest.mark.parametrize("script", ["ensure_indexes.py", "backfill_display_rank.py", "refresh_cache.py"])
def test_apply_refused_without_env_gate(script):
    r = run_script(script, "--apply", "--uri", "mongodb://127.0.0.1:1/x", *(["--categories", "sale"] if script == "refresh_cache.py" else []))
    assert r.returncode == 2
    assert "HOMZ_ALLOW_WRITES=1" in r.stderr


def test_refresh_dry_run_sends_nothing_and_lists_tags():
    r = run_script("refresh_cache.py", "--categories", "sale,rent")
    assert r.returncode == 0 and "DRY RUN" in r.stdout
    assert "properties:sale" in r.stdout and "properties:rent" in r.stdout and "aggregates" in r.stdout


def test_build_tags_limits():
    ids = {"sale": {f"magicbricks:{i}" for i in range(10)}}
    tags = RC.build_tags({"sale"}, ids, {})
    assert "property:magicbricks:3" in tags and "properties:sale" in tags
    many = {"sale": {f"magicbricks:{i}" for i in range(RC.ID_TAG_LIMIT + 1)}}
    tags = RC.build_tags({"sale"}, many, {})
    assert not any(t.startswith("property:") for t in tags)
    assert all("," not in t and len(t.encode()) <= RC.MAX_TAG_BYTES for t in tags)
    assert list(RC.chunks(list(range(35)), RC.MAX_TAGS_PER_CALL))[-1] == [32, 33, 34]


def test_index_plan_uses_real_field_names_and_ends_with_sort_key():
    names = [i[1] for i in INDEXES]
    assert len(names) == len(set(names))
    for coll, name, key, _ in INDEXES:
        fields = [k for k, _ in key]
        assert "segment" not in fields  # a price band here, not the category
        if "rank" in name:
            assert fields[-2:] == ["display_rank", "_id"]
    assert ("projects", "ix_api_scraped", [("scraped_at", -1)]) in [(c, n, k) for c, n, k, _ in INDEXES]


def test_ensure_indexes_plan_and_apply_on_mongomock():
    items = EI.plan(None)
    assert {i["status"] for i in items} == {"create"} and len(items) == len(INDEXES)
    client = mongomock.MongoClient()
    done = EI.apply_plan(client, "homz", items)
    assert set(done) == {i[1] for i in INDEXES}
    info = client["homz"]["properties"].index_information()
    assert "ix_api_rank" in info


class _NoMaxTime:
    """mongomock's find() rejects max_time_ms; drop it for the sync read-only path in this test."""

    def __init__(self, coll):
        self._c = coll
        self.name = coll.name

    def find(self, *a, **kw):
        kw.pop("max_time_ms", None)
        return self._c.find(*a, **kw)


class _BulkShim:
    """mongomock + this pymongo disagree on bulk_write(UpdateOne); emulate it with update_one."""

    def __init__(self, coll):
        self._c = coll

    def bulk_write(self, ops, ordered=False):
        for op in ops:
            self._c.update_one(op._filter, op._doc)


class _RawDB:
    def __init__(self, raw):
        self.raw = raw

    def __getitem__(self, n):
        return _BulkShim(self.raw[n])


class _DB:
    def __init__(self, raw):
        self.raw = raw

    def __getitem__(self, n):
        return _NoMaxTime(self.raw[n])


def test_backfill_is_dry_by_default_idempotent_and_only_touches_rank_fields(sample):
    raw = mongomock.MongoClient()["homz"]
    props = [FX.property_doc(r, with_rank=False) for r in sample["sale"][:40] + sample["rent"][:20]]
    projs = [FX.project_doc(r, "residential", with_rank=False) for r in sample["residential"][:20]]
    raw["properties"].insert_many(copy.deepcopy(props))
    raw["projects"].insert_many(copy.deepcopy(projs))
    ro = ReadOnlyDatabase(_DB(raw))

    dry = BF.run(ro)
    assert dry["properties"]["to_update"] == 60 and dry["projects"]["to_update"] == 20
    assert raw["properties"].count_documents({"display_rank": {"$exists": True}}) == 0  # nothing written

    applied = BF.run(ro, raw_db=_RawDB(raw), apply=True)
    assert applied["properties"]["to_update"] == 60
    again = BF.run(ro, raw_db=_RawDB(raw), apply=True)
    assert again["properties"]["to_update"] == 0 and again["projects"]["to_update"] == 0

    for p in props:
        got = raw["properties"].find_one({"_id": p["_id"]})
        expect = FX.property_doc(next(r for r in sample["sale"] + sample["rent"] if r["id"] == p["_id"]))["display_rank"]
        assert got["display_rank"] == expect
        strip = lambda d: {k: (v.replace(tzinfo=None) if hasattr(v, "tzinfo") else v) for k, v in d.items() if k != "display_rank"}  # noqa: E731
        assert strip(got) == strip(p)  # nothing else changed
    kinds = {d["feed_kind"] for d in raw["projects"].find()}
    assert kinds <= {"residential", "commercial"}


def test_backfill_zero_for_duplicates_and_unpublishable(sample):
    raw = mongomock.MongoClient()["homz"]
    d = FX.property_doc(sample["sale"][0], with_rank=False)
    dup = {**copy.deepcopy(d), "_id": "x:dup", "canonical_id": "x:y"}
    bare = {**copy.deepcopy(d), "_id": "x:bare", "price": None, "rent_monthly": None, "configuration": None, "amenities": []}
    raw["properties"].insert_many([d, dup, bare])
    BF.run(ReadOnlyDatabase(_DB(raw)), raw_db=_RawDB(raw), apply=True, collections=("properties",))
    assert raw["properties"].find_one({"_id": "x:dup"})["display_rank"] == 0
    assert raw["properties"].find_one({"_id": "x:bare"})["display_rank"] == 0
    assert raw["properties"].find_one({"_id": d["_id"]})["display_rank"] > 0


def test_backfill_feed_snapshot_is_stored_once_and_used_for_order(sample, tmp_path):
    import json as _json

    rows = sample["sale"][:30]
    feed = tmp_path / "ggnSaleProperties.json"
    feed.write_text(_json.dumps({"results": list(reversed(rows))}), encoding="utf8")  # a feed order unlike first_seen order
    snap = BF.load_feed_snapshot(tmp_path)
    assert snap == {r["id"]: i for i, r in enumerate(reversed(rows))}

    raw = mongomock.MongoClient()["homz"]
    raw["properties"].insert_many([FX.property_doc(r, with_rank=False) for r in rows])
    ro = ReadOnlyDatabase(_DB(raw))
    dry = BF.run(ro, collections=("properties",), snapshot={"properties": snap})
    assert dry["properties"]["to_update"] == 30 and raw["properties"].count_documents({"feed_pos": {"$exists": True}}) == 0
    BF.run(ro, raw_db=_RawDB(raw), apply=True, collections=("properties",), snapshot={"properties": snap})
    docs = {d["_id"]: d for d in raw["properties"].find()}
    assert {i: d["feed_pos"] for i, d in docs.items()} == snap
    # idempotent, and a later run with a different snapshot never replaces a stored feed_pos
    other = {i: 999 for i in snap}
    again = BF.run(ro, raw_db=_RawDB(raw), apply=True, collections=("properties",), snapshot={"properties": other})
    assert again["properties"]["to_update"] == 0
    # within one rank group the stored order is the feed order
    by_group = {}
    for d in sorted(docs.values(), key=lambda d: (-d["display_rank"], d["_id"])):
        by_group.setdefault(d["display_rank"] // 10**10, []).append(d["feed_pos"])
    assert all(v == sorted(v) for v in by_group.values())
    # a row scraped later (no snapshot) lands after the snapshotted rows of its group
    late = FX.property_doc(rows[0], with_rank=False)
    late["_id"] = "magicbricks:late"
    raw["properties"].insert_one(late)
    BF.run(ro, raw_db=_RawDB(raw), apply=True, collections=("properties",), snapshot={"properties": snap})
    g = raw["properties"].find_one({"_id": rows[0]["id"]})["display_rank"] // 10**10
    in_group = sorted((d for d in raw["properties"].find() if d["display_rank"] // 10**10 == g), key=lambda d: (-d["display_rank"], d["_id"]))
    assert in_group[-1]["_id"] == "magicbricks:late" and "feed_pos" not in in_group[-1]


def test_backfill_project_snapshot_is_keyed_by_project_url(sample, tmp_path):
    import json as _json

    rows = sample["residential"][:15]
    (tmp_path / "ggnResidentialProjects.json").write_text(_json.dumps({"results": list(reversed(rows))}), encoding="utf8")
    snap = BF.load_project_snapshot(tmp_path)
    assert snap == {r["projectUrl"]: i for i, r in enumerate(reversed(rows))}
    raw = mongomock.MongoClient()["homz"]
    docs = [FX.project_doc(r, "residential", with_rank=False) for r in rows]
    raw["projects"].insert_many(copy.deepcopy(docs))
    BF.run(ReadOnlyDatabase(_DB(raw)), raw_db=_RawDB(raw), apply=True, collections=("projects",), snapshot={"projects": snap})
    got = {d["_id"]: d["feed_pos"] for d in raw["projects"].find()}
    assert got == {FX.project_id_from_row(r): snap[r["projectUrl"]] for r in rows}
    ranks = {d["_id"]: d["display_rank"] for d in raw["projects"].find()}
    assert all(v > 0 for v in ranks.values())  # project rank itself is unchanged by the snapshot
