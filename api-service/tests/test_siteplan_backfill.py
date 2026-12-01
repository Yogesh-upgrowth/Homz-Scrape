"""backfill_site_plan.py: dry-run default, gate, idempotent, only the `site` field is written."""

import copy
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import mongomock

import feedfixtures as FX
from app.readonly import ReadOnlyDatabase
from test_scripts import _DB, _RawDB, run_script  # shims shared with the other script tests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backfill_site_plan as BS  # noqa: E402

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _setup(sample):
    raw = mongomock.MongoClient()["homz"]
    props = [FX.property_doc(r, with_rank=True) for r in sample["sale"][:60] + sample["rent"][:60]]
    raw["properties"].insert_many(copy.deepcopy(props))
    return raw, ReadOnlyDatabase(_DB(raw)), props


def test_apply_refused_without_env_gate():
    r = run_script("backfill_site_plan.py", "--apply", "--uri", "mongodb://127.0.0.1:1/x")
    assert r.returncode == 2 and "HOMZ_ALLOW_WRITES=1" in r.stderr


def test_dry_run_writes_nothing_apply_writes_site_only_and_is_idempotent(sample):
    raw, ro, props = _setup(sample)
    before = {d["_id"]: {k: v for k, v in d.items() if k != "site"} for d in raw["properties"].find()}
    dry = BS.run(ro, now=NOW, categories=("sale", "rent"))
    assert dry["sale"]["to_update"] > 0 and dry["rent"]["to_update"] > 0
    assert raw["properties"].count_documents({"site": {"$exists": True}}) == 0

    applied = BS.run(ro, raw_db=_RawDB(raw), apply=True, now=NOW, categories=("sale", "rent"))
    n = applied["sale"]["to_update"] + applied["rent"]["to_update"]
    assert n == raw["properties"].count_documents({"site": {"$exists": True}}) > 0
    after = {d["_id"]: {k: v for k, v in d.items() if k != "site"} for d in raw["properties"].find()}
    assert after == before  # nothing but `site` changed

    again = BS.run(ro, raw_db=_RawDB(raw), apply=True, now=NOW, categories=("sale", "rent"))
    assert again["sale"]["to_update"] == 0 and again["rent"]["to_update"] == 0
    doc = raw["properties"].find_one({"site": {"$exists": True}})
    s = doc["site"]
    assert s["v"] == 1 and isinstance(s["pos"], int) and isinstance(s["slug"], str) and "reasons" in s
    # positions are contiguous per category
    from app.params import listing_types_for

    for cat in ("sale", "rent"):
        flt = {"site.hidden": False, "listing_type": {"$in": listing_types_for(cat)}}
        pos = sorted(d["site"]["pos"] for d in raw["properties"].find(flt))
        assert pos == list(range(len(pos)))
