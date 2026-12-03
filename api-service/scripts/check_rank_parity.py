"""Parity: does display_rank order the feed exactly like the site's TypeScript sorts?

    python scripts/check_rank_parity.py [--site <Homzrealtor-main>] [--segments ggnSaleProperties,...]

For each feed segment it
  1. runs the site's real sortDemotedLast(sortByReraFirst(sortByImageFirst(rows))) through node
     (scripts/ts_rank_oracle.js; read-only use of the site's own `typescript` package),
  2. SNAPSHOT PARITY (the cut-over guarantee): rebuilds a warehouse-shaped document per feed row,
     runs the real backfill code path (backfill_display_rank.compute_updates with the feed snapshot),
     orders by (display_rank desc, _id) exactly as the API does, and requires the id order to be
     IDENTICAL, row for row, to the site's order,
  3. NEW-ROW RULE: drops the snapshot from the last 5% of rows (simulating rows scraped after the
     backfill) and checks that, per group, every snapshotted row still precedes every new row,
     snapshotted rows keep their feed order, and new rows are newest-first_seen first.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import rank as R  # noqa: E402

DEFAULT_SITE = Path(r"C:\Users\MD INTEKHAB ALAM\Desktop\Yogesh\Homzrealtor-main")
FEED = ROOT.parent / "data" / "feed"


def ts_order(feed_file: Path, site: Path) -> list[str]:
    out = subprocess.run(
        ["node", "--max-old-space-size=4096", str(ROOT / "scripts" / "ts_rank_oracle.js"), str(feed_file), str(site)],
        capture_output=True, text=True, check=True, timeout=600,
    )
    return json.loads(out.stdout)


def check(segment: str, site: Path) -> dict:
    sys.path.insert(0, str(ROOT / "tests"))
    sys.path.insert(0, str(ROOT / "scripts"))
    import feedfixtures as FX
    import backfill_display_rank as BF

    path = FEED / f"{segment}.json"
    rows = json.loads(path.read_text(encoding="utf8"))["results"]
    expected = ts_order(path, site)
    n = len(rows)
    by_id = {r["id"]: r for r in rows}
    snapshot = BF.load_feed_snapshot(FEED)
    docs = [FX.property_doc(r, with_rank=False) for r in rows]

    def ranked(ds, snap):
        ups, _ = BF.compute_updates("properties", ds, snap)
        rank = {i: f["display_rank"] for i, f in ups}
        return rank, {i: f.get("feed_pos") for i, f in ups}

    rank, _ = ranked(docs, snapshot)
    served = [d["_id"] for d in docs if rank.get(d["_id"], 0) > 0]
    order = sorted(served, key=lambda i: (-rank[i], i))
    # 3. new-row rule on the tail 5%
    cut = int(n * 0.95)
    snap2 = {rid: pos for rid, pos in snapshot.items() if pos < cut and rid in by_id}
    rank2, _ = ranked(docs, snap2)
    order2 = sorted(rank2, key=lambda i: (-rank2[i], i))
    seen = {}
    new_rule_ok = True
    first_seen = {d["_id"]: d["first_seen_at"] or d["scraped_at"] for d in docs}
    for rid in order2:
        g = R.group_index(by_id[rid])
        is_new = rid not in snap2
        prev = seen.get(g)
        if prev is not None:
            prev_new, prev_key = prev
            if prev_new and not is_new:
                new_rule_ok = False  # a snapshotted row after a new row
            elif not prev_new and not is_new and snap2[rid] < prev_key:
                new_rule_ok = False  # snapshotted rows out of feed order
            elif prev_new and is_new and first_seen[rid] > prev_key:
                new_rule_ok = False  # new rows not newest-first
        seen[g] = (is_new, first_seen[rid] if is_new else snap2[rid])
    counts = {}
    for i in expected:
        g = R.group_index(by_id[i])
        counts[g] = counts.get(g, 0) + 1
    return {
        "segment": segment, "rows": n, "served": len(served),
        "snapshot_order_identical_to_site_row_for_row": order == expected,
        "rows_at_identical_position": sum(1 for a, b in zip(order, expected) if a == b),
        "new_rows_after_snapshot_newest_first": new_rule_ok,
        "group_sizes": dict(sorted(counts.items())),
    }


def _dt(iso):
    from datetime import datetime

    try:
        return datetime.fromisoformat(iso) if iso else None
    except ValueError:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default=str(DEFAULT_SITE))
    ap.add_argument("--segments", default="ggnSaleProperties,ggnRentProperties,ggnCommercialProperties")
    args = ap.parse_args()
    ok = True
    for seg in args.segments.split(","):
        res = check(seg, Path(args.site))
        print(json.dumps(res))
        ok &= res["snapshot_order_identical_to_site_row_for_row"] and res["new_rows_after_snapshot_newest_first"]
    print("PARITY OK" if ok else "PARITY FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
