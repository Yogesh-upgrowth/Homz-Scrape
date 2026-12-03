"""Parity: the precomputed per-listing unit comparison (app/siteplan/comparison.py) equals the site's
real buildUnitComparison for EVERY Sale and Rent listing.

    python scripts/check_comparison_parity.py [--site <dir>] [--categories Sale,Rent] [--out <dir>] [--reuse]

The oracle (ts_comparison_oracle.js) runs the real unitComparison.ts / listingContext.ts /
normalize.ts formatters; Python rebuilds from the raw feed through the sanitize, unitFacts,
extractProjectName and price-context ports. Equality is deep and exact (strings included).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

DEFAULT_SITE = Path(r"C:\Users\MD INTEKHAB ALAM\Desktop\Yogesh\Homzrealtor-api")
FEED = ROOT.parent / "data" / "feed"
FILE = {"Sale": "ggnSaleProperties", "Rent": "ggnRentProperties"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default=str(DEFAULT_SITE))
    ap.add_argument("--categories", default="Sale,Rent")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "aggpar"))
    ap.add_argument("--reuse", action="store_true")
    ap.add_argument("--max-diffs", type=int, default=5)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    import backfill_site_aggregates as BSA

    bad = 0
    for cat in a.categories.split(","):
        exp_path = out / f"{cat}.comparison.json"
        t0 = time.time()
        if not (a.reuse and exp_path.exists()):
            subprocess.run(["node", "--max-old-space-size=5000", str(ROOT / "scripts" / "ts_comparison_oracle.js"),
                            str(FEED), cat, a.site, str(out)], check=True, capture_output=True, text=True, timeout=3600)
        t1 = time.time()
        expected = json.loads(exp_path.read_text(encoding="utf8"))
        raw = {c: json.loads((FEED / f"{FILE[c]}.json").read_text(encoding="utf8"))["results"] for c in ("Sale", "Rent")}
        got = BSA.comparisons_for(raw[cat], raw["Rent" if cat == "Sale" else "Sale"], cat)
        got = json.loads(json.dumps(got))
        diffs = [(i, got.get(i), e) for i, e in expected.items() if got.get(i) != e]
        extra = set(got) - set(expected)
        with_cmp = sum(1 for v in expected.values() if v["comparisons"])
        print(f"{cat}: {len(expected)} listings ({with_cmp} with a comparison), "
              f"{'IDENTICAL' if not diffs and not extra else f'{len(diffs)} DIFFER, {len(extra)} extra'} "
              f"(oracle {t1 - t0:.0f}s, python {time.time() - t1:.0f}s)")
        for i, g, e in diffs[: a.max_diffs]:
            print("  ", i)
            print("     python:", json.dumps(g)[:600])
            print("     ts    :", json.dumps(e)[:600])
        bad += len(diffs) + len(extra)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
