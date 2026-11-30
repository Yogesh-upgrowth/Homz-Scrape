"""Compute and store `display_rank` (+ `feed_kind` on projects). Doubles as the post-scrape step.

    python scripts/backfill_display_rank.py                    # DRY RUN: counts + sample, no writes
    python scripts/backfill_display_rank.py --since-hours 36   # post-scrape mode (only new/changed/unranked)
    HOMZ_ALLOW_WRITES=1 python scripts/backfill_display_rank.py --apply   # owner only

The ordering rule lives in app/rank.py and is parity-checked against the site's
TypeScript (scripts/check_rank_parity.py). Writes are idempotent: only documents
whose stored value differs are updated, via bulk $set of the two derived fields.
Never touches any other field.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

sys.path.insert(0, __import__("os").path.dirname(__file__))
from _common import connect_readonly, raw_client, resolve_uri  # noqa: E402

from app import mapping  # noqa: E402
from app.localenv import mask_uri  # noqa: E402
from app.rank import GROUP_SPAN  # noqa: E402
from app.writeguard import add_apply_flag, require_apply_allowed  # noqa: E402

BATCH = 500


def compute_updates(collection: str, docs) -> tuple[list[tuple[str, dict]], Counter]:
    """[(id, {$set fields})] for docs whose stored values differ, plus a distribution counter."""
    updates, dist = [], Counter()
    for d in docs:
        if collection == "properties":
            rank = mapping.compute_property_rank(d)
            fields = {"display_rank": rank}
            dist["unserved" if rank == 0 else f"group{5 - rank // GROUP_SPAN}"] += 1
        else:
            rank, kind = mapping.compute_project_rank(d)
            fields = {"display_rank": rank, **({"feed_kind": kind} if kind else {})}
            dist["unserved" if rank == 0 else f"{kind}/{'img' if rank >= 2 * GROUP_SPAN else 'noimg'}"] += 1
        if any(d.get(k) != v for k, v in fields.items()):
            updates.append((d["_id"], fields))
    return updates, dist


def scan_filter(since_hours: float | None) -> dict:
    if since_hours is None:
        return {}
    cutoff = datetime.now(timezone.utc) - timedelta(hours=since_hours)
    return {"$or": [{"display_rank": {"$exists": False}}, {"scraped_at": {"$gte": cutoff}}, {"last_seen_at": {"$gte": cutoff}}]}


def run(db, *, raw_db=None, apply: bool = False, since_hours: float | None = None,
        limit: int | None = None, collections=("properties", "projects")) -> dict:
    """`db` is read-only; `raw_db` (a raw pymongo database) is only used when apply=True."""
    summary = {}
    for coll in collections:
        proj = mapping.PROPERTY_PROJECTION if coll == "properties" else mapping.PROJECT_PROJECTION
        cursor = db[coll].find(scan_filter(since_hours), proj, max_time_ms=60000).sort("_id", 1)
        if limit:
            cursor = cursor.limit(limit)
        seen = changed = 0
        dist: Counter = Counter()
        batch: list = []

        def flush() -> None:
            nonlocal changed
            if not batch:
                return
            ups, d = compute_updates(coll, batch)
            dist.update(d)
            changed += len(ups)
            if apply and ups:
                from pymongo import UpdateOne

                raw_db[coll].bulk_write([UpdateOne({"_id": i}, {"$set": f}) for i, f in ups], ordered=False)
            batch.clear()

        for doc in cursor:
            seen += 1
            batch.append(doc)
            if len(batch) >= BATCH:
                flush()
        flush()
        summary[coll] = {"scanned": seen, "to_update": changed, "distribution": dict(dist)}
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uri")
    ap.add_argument("--database")
    ap.add_argument("--since-hours", type=float)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--collection", choices=["properties", "projects"])
    add_apply_flag(ap)
    args = ap.parse_args()
    apply = require_apply_allowed(args)
    import os

    uri = resolve_uri(args.uri)
    dbname = args.database or os.environ.get("HOMZ_MONGODB_DATABASE", "homz")
    ro, error = connect_readonly(uri)
    print(f"== backfill_display_rank [{'APPLY' if apply else 'DRY RUN (no writes)'}] db={dbname} uri={mask_uri(uri)}")
    if ro is None:
        print(f"!! cannot connect: {error}")
        return 1
    raw_db = raw_client(uri)[dbname] if apply else None
    cols = (args.collection,) if args.collection else ("properties", "projects")
    summary = run(ro[dbname], raw_db=raw_db, apply=apply, since_hours=args.since_hours, limit=args.limit, collections=cols)
    for coll, s in summary.items():
        print(f"  {coll}: scanned={s['scanned']} {'updated' if apply else 'would update'}={s['to_update']} distribution={s['distribution']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
