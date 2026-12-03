"""One-time repair: restore degraded content fields in Atlas from the feed the site serves today.

    python scripts/repair_from_feed.py --feed-dir <live feed dir> --plan-out plan.json      # DRY RUN: scan + plan, no writes
    HOMZ_ALLOW_WRITES=1 python scripts/repair_from_feed.py --apply --plan plan.json \\
        --feed-dir <live feed dir> --backup-dir <dir outside any repo>                       # owner-approved write
    HOMZ_ALLOW_WRITES=1 python scripts/repair_from_feed.py --revert <backup.json> --apply    # put the BEFORE values back

Why: a scrape run (2026-11-29) wrote degraded records for some listings (price/rent null, images/specifications/
amenities empty, location reduced to the city, listing_type "unknown", project configurations empty, ...) after
the last feed export, so the site (still reading the feed) shows the rich old row while the API would show the
degraded one. See DECISIONS_NEEDED.md (repair + ETL guard).

What it does, per feed row (Sale / Rent / Commercial / Pg properties, Residential / Commercial projects):
  1. builds the exporter-equivalent row of the stored document (app.mapping) and compares it with the feed row
     on every CONTENT field (freshness fields firstSeenAt / lastSeenAt / removedAt / updatedAt are ignored);
  2. for a document that differs, plans a $set of exactly the stored fields behind the differing fields
     (app/restore.py, inverse of the exporter), and VERIFIES that the patched document reproduces the feed row;
     a plan that does not verify is reported and never written;
  3. never touches lifecycle fields (first_seen_at, last_seen_at, scraped_at, is_active, delisted_at, created_at,
     updated_at), ids, source ids, canonical_id (duplicates are left as dedupe decided), display_rank / feed_pos /
     site.* (re-run the derived steps afterwards: backfill_display_rank, backfill_site_plan,
     backfill_site_aggregates, the project catalogue build);
  4. apply: re-reads ONLY the planned documents in full, re-plans from the fresh document (a document whose plan
     no longer matches the dry run is skipped), saves the BEFORE value of every field it will touch to the backup
     JSON (written and flushed first), then bulk-$sets, guarded by the document's scraped_at / last_seen_at so a
     concurrent scrape is never overwritten. Idempotent: a second run finds nothing to change.

The default is a dry run; --apply needs HOMZ_ALLOW_WRITES=1.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _common import connect_readonly, raw_client, resolve_uri  # noqa: E402

from app import mapping, restore  # noqa: E402
from app.localenv import mask_uri  # noqa: E402
from app.writeguard import add_apply_flag, require_apply_allowed  # noqa: E402

DEFAULT_FEED_DIR = Path(__file__).resolve().parents[2] / "data" / "feed"
PROPERTY_SEGMENTS = ("ggnSaleProperties", "ggnRentProperties", "ggnCommercialProperties", "ggnPgProperties")
PROJECT_SEGMENTS = ("ggnResidentialProjects", "ggnCommercialProjects")
EXTRA = {"city": 1}
LIFECYCLE_GUARD = ("scraped_at", "last_seen_at")
MISSING = {"$missing": True}


def feed_rows(feed_dir: Path, seg: str) -> list[dict]:
    return json.loads((Path(feed_dir) / f"{seg}.json").read_text(encoding="utf8"))["results"]


def scan_properties(db, feed_dir: Path, report: Counter, examples: dict):
    """yield (id, plan) for property documents whose content differs from their feed row."""
    for seg in PROPERTY_SEGMENTS:
        rows = {r["id"]: r for r in feed_rows(feed_dir, seg)}
        ids = list(rows)
        report[f"feed:{seg}"] = len(ids)
        found = 0
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for doc in db["properties"].find({"_id": {"$in": chunk}}, {**mapping.PROPERTY_PROJECTION, **EXTRA}, max_time_ms=60000):
                found += 1
                if doc.get("canonical_id") is not None:
                    report["skipped_duplicate"] += 1  # dedupe decided; not ours to undo
                    continue
                p = restore.plan("property", doc, rows[doc["_id"]])
                if p:
                    yield seg, doc["_id"], p
        report[f"missing_in_atlas:{seg}"] = len(ids) - found
        del rows


def scan_projects(db, feed_dir: Path, report: Counter):
    feed = {}
    for seg in PROJECT_SEGMENTS:
        for r in feed_rows(feed_dir, seg):
            feed[r["projectUrl"]] = (seg, r)
    seen = set()
    for doc in db["projects"].find({}, {**mapping.PROJECT_PROJECTION, **EXTRA}, max_time_ms=60000):
        if doc.get("canonical_id") is not None:
            continue
        rec = mapping.project_record(doc)
        if rec is None:
            continue
        url = rec.project_url
        hit = feed.get(url)
        if hit is None:
            continue
        seen.add(url)
        p = restore.plan("project", doc, hit[1])
        if p:
            yield hit[0], doc["_id"], p
    report["project_feed_rows"] = len(feed)
    report["project_feed_rows_missing_in_atlas"] = len(set(feed) - seen)


def dry_run(db, feed_dir: Path, plan_out: Path | None) -> dict:
    report: Counter = Counter()
    entries: list[dict] = []
    fields: dict[str, Counter] = {}
    unverified = []
    for coll, gen in (("properties", scan_properties(db, feed_dir, report, {})), ("projects", scan_projects(db, feed_dir, report))):
        for seg, _id, p in gen:
            report[f"{seg}:docs_to_repair"] += 1
            report["verified" if p["verified"] else "UNVERIFIED"] += 1
            for f in p["fields"]:
                fields.setdefault(seg, Counter())[f] += 1
            if p["verified"]:
                entries.append({"collection": coll, "_id": _id, "segment": seg, "fields": p["fields"], "paths": sorted(p["patch"])})
            else:
                unverified.append({"collection": coll, "_id": _id, "left": p["left"]})
    result = {"entries": entries, "unverified": unverified, "report": dict(report),
              "fields": {s: dict(c.most_common()) for s, c in fields.items()}}
    if plan_out:
        Path(plan_out).write_text(json.dumps(result, indent=1, default=str), encoding="utf8")
    return result


def _before(doc: dict, paths) -> dict:
    out = {}
    for p in paths:
        cur, ok = doc, True
        for part in p.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        out[p] = cur if ok else MISSING
    return out


def apply_plan(db, raw_db, feed_dir: Path, plan: dict, backup_dir: Path) -> dict:
    from bson import json_util
    from pymongo import UpdateOne

    by_coll: dict[str, dict[str, dict]] = {"properties": {}, "projects": {}}
    for e in plan["entries"]:
        by_coll[e["collection"]][e["_id"]] = e
    # feed rows for the planned documents only
    feed_prop: dict[str, dict] = {}
    for seg in PROPERTY_SEGMENTS:
        for r in feed_rows(feed_dir, seg):
            if r["id"] in by_coll["properties"]:
                feed_prop[r["id"]] = r
    feed_proj: dict[str, dict] = {}
    for seg in PROJECT_SEGMENTS:
        for r in feed_rows(feed_dir, seg):
            feed_proj[r["projectUrl"]] = r

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / f"repair-backup-{stamp}.json"
    ops: dict[str, list] = {"properties": [], "projects": []}
    backup: list[dict] = []
    skipped = []
    for coll, ents in by_coll.items():
        ids = list(ents)
        for i in range(0, len(ids), 100):
            for doc in db[coll].find({"_id": {"$in": ids[i:i + 100]}}, max_time_ms=60000):
                e = ents[doc["_id"]]
                kind = "property" if coll == "properties" else "project"
                if kind == "property":
                    fr = feed_prop.get(doc["_id"])
                else:
                    rec = mapping.project_record(doc)
                    fr = feed_proj.get(rec.project_url) if rec else None
                p = restore.plan(kind, doc, fr) if fr else None
                if not p or not p["verified"] or sorted(p["fields"]) != sorted(e["fields"]):
                    skipped.append({"collection": coll, "_id": doc["_id"], "reason": "plan changed or unverified since the dry run"})
                    continue
                before = _before(doc, p["patch"])
                guard = {"_id": doc["_id"], **{k: doc[k] for k in LIFECYCLE_GUARD if doc.get(k) is not None}}
                backup.append({"collection": coll, "_id": doc["_id"], "guard": guard, "before": before, "after": p["patch"], "fields": p["fields"]})
                ops[coll].append(UpdateOne(guard, {"$set": p["patch"]}))
    backup_path.write_text(json_util.dumps({"created": stamp, "docs": backup}, indent=1), encoding="utf8")
    print(f"  backup written: {backup_path} ({len(backup)} documents)")
    written = Counter()
    for coll, o in ops.items():
        if o:
            res = raw_db[coll].bulk_write(o, ordered=False)
            written[coll] = res.modified_count
            written[f"{coll}:matched"] = res.matched_count
    return {"written": dict(written), "skipped": skipped, "backup": str(backup_path)}


def revert(raw_db, backup_file: Path) -> dict:
    from bson import json_util
    from pymongo import UpdateOne

    data = json_util.loads(Path(backup_file).read_text(encoding="utf8"))
    ops: dict[str, list] = {}
    for d in data["docs"]:
        sets = {k: v for k, v in d["before"].items() if v != MISSING}
        unsets = {k: "" for k, v in d["before"].items() if v == MISSING}
        upd = {**({"$set": sets} if sets else {}), **({"$unset": unsets} if unsets else {})}
        ops.setdefault(d["collection"], []).append(UpdateOne({"_id": d["_id"]}, upd))
    out = {}
    for coll, o in ops.items():
        out[coll] = raw_db[coll].bulk_write(o, ordered=False).modified_count
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uri")
    ap.add_argument("--database")
    ap.add_argument("--feed-dir", default=str(DEFAULT_FEED_DIR), help="the feed the site serves today (live copy)")
    ap.add_argument("--plan-out", help="dry run: write the plan (ids, fields) here")
    ap.add_argument("--plan", help="apply: the plan file from a dry run")
    ap.add_argument("--backup-dir", help="apply: where the BEFORE-values backup JSON goes (keep it out of any repo)")
    ap.add_argument("--revert", metavar="BACKUP", help="restore the BEFORE values from a backup (needs --apply)")
    add_apply_flag(ap)
    args = ap.parse_args()
    apply = require_apply_allowed(args)
    uri = resolve_uri(args.uri)
    dbname = args.database or os.environ.get("HOMZ_MONGODB_DATABASE", "homz")
    ro, error = connect_readonly(uri)
    print(f"== repair_from_feed [{'APPLY' if apply else 'DRY RUN (no writes)'}] db={dbname} uri={mask_uri(uri)}")
    if ro is None:
        print(f"!! cannot connect: {error}")
        return 1
    if args.revert:
        if not apply:
            print("revert is a write: pass --apply (and HOMZ_ALLOW_WRITES=1)")
            return 2
        print("  reverted:", revert(raw_client(uri)[dbname], Path(args.revert)))
        return 0
    feed_dir = Path(args.feed_dir)
    if not apply:
        r = dry_run(ro[dbname], feed_dir, Path(args.plan_out) if args.plan_out else None)
        print("  report:", json.dumps(r["report"], indent=1))
        print("  fields per segment:", json.dumps(r["fields"], indent=1))
        print(f"  planned documents: {len(r['entries'])}; unverified (never written): {len(r['unverified'])}")
        for u in r["unverified"][:10]:
            print("   !!", u)
        return 0
    if not args.plan or not args.backup_dir:
        print("apply needs --plan and --backup-dir")
        return 2
    plan = json.loads(Path(args.plan).read_text(encoding="utf8"))
    res = apply_plan(ro[dbname], raw_client(uri)[dbname], feed_dir, plan, Path(args.backup_dir))
    print("  result:", json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
