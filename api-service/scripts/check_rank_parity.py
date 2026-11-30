"""Parity: does display_rank order the feed exactly like the site's TypeScript sorts?

    python scripts/check_rank_parity.py [--site <Homzrealtor-main>] [--segments ggnSaleProperties,...]

For each feed segment it
  1. runs the site's real sortDemotedLast(sortByReraFirst(sortByImageFirst(rows))) through node
     (scripts/ts_rank_oracle.js; read-only use of the site's own `typescript` package),
  2. builds display_rank from the same rows with the tiebreak set to the feed position, and checks
     the ordering is IDENTICAL, row for row (this validates the grouping logic completely),
  3. builds production display_rank (oldest-first-seen tiebreak) and checks the six-group sequence is
     identical to the site's, and reports how many rows also keep the exact same position (the
     within-group order is the one intentional deviation, see app/rank.py).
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
from app.rank import GROUP_SPAN  # noqa: E402

DEFAULT_SITE = Path(r"C:\Users\MD INTEKHAB ALAM\Desktop\Yogesh\Homzrealtor-main")
FEED = ROOT.parent / "data" / "feed"


def ts_order(feed_file: Path, site: Path) -> list[str]:
    out = subprocess.run(
        ["node", "--max-old-space-size=4096", str(ROOT / "scripts" / "ts_rank_oracle.js"), str(feed_file), str(site)],
        capture_output=True, text=True, check=True, timeout=600,
    )
    return json.loads(out.stdout)


def check(segment: str, site: Path) -> dict:
    path = FEED / f"{segment}.json"
    rows = json.loads(path.read_text(encoding="utf8"))["results"]
    expected = ts_order(path, site)
    n = len(rows)
    by_id = {r["id"]: r for r in rows}
    # 2. exact: tiebreak = feed position (earlier = higher rank)
    exact = sorted(
        range(n),
        key=lambda i: (-((5 - R.group_index(rows[i])) * GROUP_SPAN + (GROUP_SPAN - 1 - i)), i),
    )
    exact_ids = [rows[i]["id"] for i in exact]
    # 3. production: oldest first_seen first
    prod = sorted(rows, key=lambda r: (-((5 - R.group_index(r)) * GROUP_SPAN + R.tiebreak(_dt(r.get("firstSeenAt")))), r["id"]))
    prod_groups = [R.group_index(r) for r in prod]
    ts_groups = [R.group_index(by_id[i]) for i in expected]
    same_pos = sum(1 for a, b in zip(expected, (r["id"] for r in prod)) if a == b)
    pos_ts = {rid: i for i, rid in enumerate(expected)}
    disp = sorted(abs(pos_ts[r["id"]] - i) for i, r in enumerate(prod))
    counts = {}
    for g in ts_groups:
        counts[g] = counts.get(g, 0) + 1
    return {
        "segment": segment, "rows": n,
        "exact_order_identical_to_site": exact_ids == expected,
        "group_sequence_identical_to_site": prod_groups == ts_groups,
        "rows_at_identical_position_with_production_tiebreak": same_pos,
        "median_position_shift_pct_of_segment": round(100 * disp[len(disp) // 2] / n, 2),
        "p90_position_shift_pct_of_segment": round(100 * disp[int(len(disp) * 0.9)] / n, 2),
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
        ok &= res["exact_order_identical_to_site"] and res["group_sequence_identical_to_site"]
    print("PARITY OK" if ok else "PARITY FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
