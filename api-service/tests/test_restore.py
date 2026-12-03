"""app/restore.py: repair a degraded stored document from the feed row (offline, feed sample)."""

from __future__ import annotations

import copy

import feedfixtures as FX
import pytest

from app import mapping, restore


def _degrade_rent(doc: dict) -> dict:
    d = copy.deepcopy(doc)
    d.update({"rent_monthly": None, "amenities": [], "specifications": {}, "images": []})
    d["location"] = {**d["location"], "sector": None, "sub_locality": None, "locality": None}
    return d


def _degrade_unknown_type(doc: dict) -> dict:
    d = copy.deepcopy(doc)
    d.update({"listing_type": "unknown", "price": None, "price_max": None, "specifications": {}, "images": []})
    return d


def _with_images(rows):
    return [r for r in rows if r["images"] and r["specifications"] and r["amenities"]]


def test_degraded_rent_row_is_restored_exactly(sample) -> None:
    row = _with_images(sample["rent"])[0]
    good = FX.property_doc(row, with_rank=False)
    bad = _degrade_rent(good)
    assert mapping.property_row(bad, require_publishable=False)["images"] == []

    p = restore.plan("property", bad, row)
    assert p and p["verified"], p
    assert {"rentMonthly", "images", "specifications", "amenities", "price"} <= set(p["fields"])
    fixed = restore.apply_patch(bad, p["patch"])
    out = mapping.property_row(fixed, require_publishable=False)
    assert not restore.content_diff(row, out)
    # idempotent: nothing left to repair
    assert restore.plan("property", fixed, row) is None


def test_lifecycle_and_ids_are_never_in_a_patch(sample) -> None:
    row = _with_images(sample["rent"])[0]
    p = restore.plan("property", _degrade_rent(FX.property_doc(row, with_rank=False)), row)
    forbidden = {"_id", "source", "source_id", "first_seen_at", "last_seen_at", "scraped_at", "created_at", "updated_at",
                 "is_active", "delisted_at", "canonical_id", "display_rank", "feed_pos", "site"}
    assert not forbidden & {k.split(".")[0] for k in p["patch"]}


def test_listing_type_unknown_is_restored(sample) -> None:
    row = next(r for r in _with_images(sample["sale"]) if r["priceValue"])
    bad = _degrade_unknown_type(FX.property_doc(row, with_rank=False))
    p = restore.plan("property", bad, row)
    assert p and p["verified"]
    assert "listingType" in p["fields"]
    assert restore.apply_patch(bad, p["patch"])["listing_type"] == row["listingType"]


def test_location_specificity_is_restored(sample) -> None:
    row = next(r for r in _with_images(sample["rent"]) if "," in r["location"] and not r["location"].lower().startswith("sector"))
    bad = FX.property_doc(row, with_rank=False)
    bad["location"] = {**bad["location"], "sub_locality": None, "locality": None, "sector": None}
    p = restore.plan("property", bad, row)
    assert p and p["verified"] and "location" in p["fields"]
    assert mapping.property_row(restore.apply_patch(bad, p["patch"]), require_publishable=False)["location"] == row["location"]


def test_denormalised_strings_are_never_blanked(sample) -> None:
    row = _with_images(sample["rent"])[0]
    bad = _degrade_rent(FX.property_doc(row, with_rank=False))
    bad["locality"] = "Kept Locality"
    p = restore.plan("property", bad, row)
    patched = restore.apply_patch(bad, p["patch"])
    assert patched["locality"]  # never blanked


def test_stored_image_records_are_reused_when_the_blob_matches(sample) -> None:
    row = _with_images(sample["rent"])[0]
    good = FX.property_doc(row, with_rank=False)
    bad = copy.deepcopy(good)
    bad["images"] = [{**img, "caption": "keep me", "sha256": "abc"} for img in good["images"][:1]]  # only the first photo left
    p = restore.plan("property", bad, row)
    assert p and p["verified"]
    kept = [i for i in p["patch"]["images"] if i.get("caption") == "keep me"]
    assert len(kept) == 1 and kept[0]["sha256"] == "abc"
    synthetic = [i for i in p["patch"]["images"] if i["url"].startswith("feed-restore://")]
    assert synthetic and all(i["blob_url"] for i in synthetic)


def test_degraded_project_is_restored(sample) -> None:
    row = next(r for r in sample["residential"] if r["priceList"] and r["images"])
    good = FX.project_doc(row, "residential", with_rank=False)
    bad = copy.deepcopy(good)
    bad.update({"configurations": [], "status": "unknown", "possession_date": None, "specifications": {}, "images": []})
    p = restore.plan("project", bad, row)
    assert p and p["verified"], p
    assert {"priceList", "BHKType", "size", "projectStatus", "images"} <= set(p["fields"])
    out = mapping.project_row(restore.apply_patch(bad, p["patch"]), require_publishable=False)
    assert not restore.content_diff(row, {k: v for k, v in out.items() if k != "id"})


def test_a_matching_document_needs_nothing(sample) -> None:
    row = sample["sale"][0]
    assert restore.plan("property", FX.property_doc(row, with_rank=False), row) is None


@pytest.mark.parametrize("seg", ["rent", "sale"])
def test_freshness_differences_alone_are_not_repaired(sample, seg) -> None:
    row = copy.deepcopy(sample[seg][0])
    doc = FX.property_doc(row, with_rank=False)
    row["lastSeenAt"], row["updatedAt"] = "2020-01-01", "2020-01-01T00:00:00+00:00"
    assert restore.plan("property", doc, row) is None


# ---------------------------------------------------------------------------
# the script: dry run -> apply (backup first, lifecycle untouched) -> revert
# ---------------------------------------------------------------------------


def test_script_dry_run_apply_and_revert(sample, tmp_path) -> None:
    import json
    import sys

    import mongomock

    sys.path.insert(0, str(restore.Path(__file__).resolve().parents[1] / "scripts"))
    import repair_from_feed as R
    from bson import json_util

    feed_dir = tmp_path / "feed"
    feed_dir.mkdir()
    rows = _with_images(sample["rent"])[:3]
    for seg in R.PROPERTY_SEGMENTS + R.PROJECT_SEGMENTS:
        (feed_dir / f"{seg}.json").write_text(json.dumps({"results": rows if seg == "ggnRentProperties" else []}), encoding="utf8")

    db = mongomock.MongoClient()["t"]

    class Raw:  # mongomock does not accept pymongo 4.20's UpdateOne in bulk_write: apply the ops one by one
        def __getitem__(self, name):
            col = db[name]

            class C:
                def bulk_write(self, ops, ordered=False):
                    n = m = 0
                    for op in ops:
                        r = col.update_one(op._filter, op._doc)
                        n += r.modified_count
                        m += r.matched_count
                    return type("R", (), {"modified_count": n, "matched_count": m})()

            return C()

    raw = Raw()
    good = [FX.property_doc(r, with_rank=False) for r in rows]
    bad = [_degrade_rent(g) for g in good]
    bad[2] = good[2]  # one healthy document: must not be planned
    db["properties"].insert_many(bad)
    before = {d["_id"]: d for d in db["properties"].find({})}

    plan = R.dry_run(db, feed_dir, None)
    assert [e["_id"] for e in plan["entries"]] == [good[0]["_id"], good[1]["_id"]]
    assert plan["unverified"] == []
    assert db["properties"].find_one({"_id": good[0]["_id"]})["rent_monthly"] is None  # dry run wrote nothing

    res = R.apply_plan(db, raw, feed_dir, plan, tmp_path / "backup")
    assert res["skipped"] == [] and res["written"]["properties"] == 2
    after = {d["_id"]: d for d in db["properties"].find({})}
    for i in (0, 1):
        doc = after[good[i]["_id"]]
        assert doc["images"] and doc["amenities"] and doc["specifications"]
        for k in ("scraped_at", "last_seen_at", "first_seen_at", "is_active", "delisted_at"):
            assert doc[k] == before[good[i]["_id"]][k], k
    assert after[good[2]["_id"]] == before[good[2]["_id"]]
    assert R.dry_run(db, feed_dir, None)["entries"] == []  # idempotent

    backup = json_util.loads(next((tmp_path / "backup").glob("repair-backup-*.json")).read_text(encoding="utf8"))
    assert {d["_id"] for d in backup["docs"]} == {good[0]["_id"], good[1]["_id"]}
    assert backup["docs"][0]["before"]["images"] == []

    R.revert(raw, next((tmp_path / "backup").glob("repair-backup-*.json")))
    reverted = {d["_id"]: d for d in db["properties"].find({})}
    for i in (0, 1):
        for k in ("images", "amenities", "specifications", "rent_monthly"):
            assert reverted[good[i]["_id"]][k] == before[good[i]["_id"]][k], k
