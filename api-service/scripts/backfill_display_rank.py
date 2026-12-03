"""Compute and store `display_rank` (+ `feed_kind` on projects). Doubles as the post-scrape step.

    python scripts/backfill_display_rank.py                    # DRY RUN: counts + sample, no writes
    python scripts/backfill_display_rank.py --since-hours 36   # post-scrape mode (only new/changed/unranked)
    HOMZ_ALLOW_WRITES=1 python scripts/backfill_display_rank.py --apply   # owner only

The ordering rule lives in app/rank.py and is parity-checked against the site's
TypeScript (scripts/check_rank_parity.py). Writes are idempotent: only documents
whose stored value differs are updated, via bulk $set of the two derived fields.
Never touches any other field.

In-group order (owner decision, option (b)): `--feed-snapshot [DIR]` reads the exporter's
data/feed/<city><Category>.json files (default ../data/feed) and stores each listing's current feed
position as `feed_pos`, so the first API pages equal today's site pages on cut-over. A `feed_pos`
that is already stored is NEVER replaced, so re-running (or the post-scrape mode without the flag)
only ranks new rows, which sort after the snapshotted ones, newest first (app/rank.py). Run the
snapshot ONCE, against the feed that matches what the site is serving at cut-over.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, __import__("os").path.dirname(__file__))
from _common import connect_readonly, raw_client, resolve_uri  # noqa: E402

from app import mapping  # noqa: E402
from app.localenv import mask_uri  # noqa: E402
from app.rank import GROUP_SPAN  # noqa: E402
from app.writeguard import add_apply_flag, require_apply_allowed  # noqa: E402

BATCH = 500
PROPERTY_SEGMENT_SUFFIXES = ("SaleProperties", "RentProperties", "CommercialProperties", "PgProperties")
DEFAULT_FEED_DIR = Path(__file__).resolve().parents[2] / "data" / "feed"


def load_feed_snapshot(feed_dir: Path, cities=("ggn",)) -> dict[str, int]:
    """{listing id: position in its segment file}, i.e. the order the site sorts from today.

    Same segment files and key (`results[i].id`) the exporter writes (`homz export feed`).
    """
    snap: dict[str, int] = {}
    for city in cities:
        for suffix in PROPERTY_SEGMENT_SUFFIXES:
            path = Path(feed_dir) / f"{city}{suffix}.json"
            if not path.exists():
                continue
            for pos, row in enumerate(json.loads(path.read_text(encoding="utf8")).get("results", [])):
                rid = row.get("id")
                if rid and rid not in snap:
                    snap[rid] = pos
    return snap


def load_project_snapshot(feed_dir: Path, cities=("ggn",)) -> dict[str, int]:
    """{projectUrl: position in its segment file}; project feed rows have no id, projectUrl identifies them."""
    snap: dict[str, int] = {}
    for city in cities:
        for suffix in ("ResidentialProjects", "CommercialProjects"):
            path = Path(feed_dir) / f"{city}{suffix}.json"
            if not path.exists():
                continue
            for pos, row in enumerate(json.loads(path.read_text(encoding="utf8")).get("results", [])):
                url = row.get("projectUrl")
                if url and url not in snap:
                    snap[url] = pos
    return snap


def compute_updates(collection: str, docs, snapshot: dict[str, int] | None = None) -> tuple[list[tuple[str, dict]], Counter]:
    """[(id, {$set fields})] for docs whose stored values differ, plus a distribution counter."""
    updates, dist = [], Counter()
    for d in docs:
        if collection == "properties":
            pos = d.get("feed_pos")
            if pos is None and snapshot:
                pos = snapshot.get(d["_id"])
            rank = mapping.compute_property_rank(d, pos)
            fields = {"display_rank": rank}
            if d.get("feed_pos") is None and pos is not None:
                fields["feed_pos"] = pos
                dist["snapshotted"] += 1
            if rank == 0:
                dist["unserved"] += 1
            elif mapping.property_category(mapping.decode_bson(d)) == "Commercial":
                dist[f"commercial/g{11 - rank // GROUP_SPAN:02d}"] += 1  # 12 groups: tier*4 + incomplete*2 + no-RERA
            else:
                dist[f"group{5 - rank // GROUP_SPAN}"] += 1
        else:
            rank, kind = mapping.compute_project_rank(d)
            fields = {"display_rank": rank, **({"feed_kind": kind} if kind else {})}
            if snapshot and d.get("feed_pos") is None:
                url = mapping.project_feed_url(d)
                if url in snapshot:  # export order only; project rank is unchanged
                    fields["feed_pos"] = snapshot[url]
                    dist["snapshotted"] += 1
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
        limit: int | None = None, collections=("properties", "projects"),
        snapshot: dict[str, dict[str, int]] | None = None) -> dict:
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
            ups, d = compute_updates(coll, batch, snapshot.get(coll) if snapshot else None)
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
    ap.add_argument("--feed-snapshot", nargs="?", const=str(DEFAULT_FEED_DIR), metavar="DIR",
                    help="store each listing's position in data/feed/*.json as feed_pos (in-group tiebreak); "
                         "run once at cut-over; default DIR=../data/feed")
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
    snapshot = None
    if args.feed_snapshot:
        snapshot = {
            "properties": load_feed_snapshot(Path(args.feed_snapshot)),
            "projects": load_project_snapshot(Path(args.feed_snapshot)),
        }
        print(f"  feed snapshot: {len(snapshot['properties'])} listing + {len(snapshot['projects'])} project positions from {args.feed_snapshot}")
        if not snapshot["properties"]:
            print("!! feed snapshot is empty (no data/feed/ggn*Properties.json found)")
            return 1
    raw_db = raw_client(uri)[dbname] if apply else None
    cols = (args.collection,) if args.collection else ("properties", "projects")
    summary = run(ro[dbname], raw_db=raw_db, apply=apply, since_hours=args.since_hours, limit=args.limit, collections=cols, snapshot=snapshot)
    for coll, s in summary.items():
        print(f"  {coll}: scanned={s['scanned']} {'updated' if apply else 'would update'}={s['to_update']} distribution={s['distribution']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
