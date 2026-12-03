"""Parity: do the Python aggregates equal what the site's real TS computes?

    python scripts/check_aggregate_parity.py [--site <Homzrealtor dir>] [--segments ggnSaleProperties,...]
                                             [--out <dir>] [--reuse] [--ported]

For each feed segment it
  1. runs scripts/ts_aggregate_oracle.js (the site's REAL sanitizeSegment, sorts, computeFacets,
     buildLocationHubs/buildSectorBhkHubs/buildLocalityFloorHubs, filterProperties and the sitemap
     composition) and writes sanitized rows + expected aggregates,
  2. runs app.siteplan.aggregates.build_aggregates on the same rows with the dependencies it does
     not own (slug, reviewListing, unitFacts.furnishing, the sitemap index plan) INJECTED from the
     oracle, so this gate isolates the aggregates port,
  3. requires every aggregate to be deeply identical (floats compared exactly).
`--ported` additionally takes those dependencies from the Python ports (app.siteplan.*) when present.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.siteplan import aggregates as A  # noqa: E402

DEFAULT_SITE = Path(r"C:\Users\MD INTEKHAB ALAM\Desktop\Yogesh\Homzrealtor-api")
FEED = ROOT.parent / "data" / "feed"
CATEGORY = {"ggnSaleProperties": "Sale", "ggnRentProperties": "Rent", "ggnCommercialProperties": "Commercial", "ggnPgProperties": "Pg"}


def run_oracle(segment: str, site: Path, out: Path) -> None:
    subprocess.run(
        ["node", "--max-old-space-size=6000", str(ROOT / "scripts" / "ts_aggregate_oracle.js"),
         str(FEED / f"{segment}.json"), CATEGORY[segment], str(site), str(out)],
        check=True, capture_output=True, text=True, timeout=1800,
    )


def diff(a, b, path="", out=None, limit=15):
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"{path}/{k}: missing in python")
            elif k not in b:
                out.append(f"{path}/{k}: missing in ts")
            else:
                diff(a[k], b[k], f"{path}/{k}", out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: len python {len(a)} != ts {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]", out, limit)
    elif a != b or type(a) is not type(b) and not (isinstance(a, (int, float)) and isinstance(b, (int, float))):
        out.append(f"{path}: python {a!r} != ts {b!r}")
    return out


SEGMENT_OF = {v: k for k, v in CATEGORY.items()}


def python_side(rows_doc: dict, side: dict, category: str, ported: bool):
    rows = rows_doc["rows"]
    titled_flags = rows_doc["titled"]
    assert [bool(r.get("title")) for r in rows] == titled_flags, "sanitize changed which rows have a title"
    plan = {pid: {"canonicalSlug": v["sitemapCanonical"]} for pid, v in side.items()}
    if ported:
        # END TO END: raw feed rows -> Python sanitize -> Python plan/review/slug/unitFacts -> aggregates
        sys.path.insert(0, str(ROOT / "scripts"))
        import backfill_site_aggregates as BSA
        from datetime import datetime, timezone

        raw = json.loads((FEED / f"{SEGMENT_OF[category]}.json").read_text(encoding="utf8"))["results"]
        return BSA.build_for_category(raw, category, datetime.now(timezone.utc))
    deps = A.Deps(
        furnishing_of=lambda p: side[p["id"]]["furnishing"] if p.get("id") in side else None,
        review_ok=lambda p: side[p["id"]]["review"],
        slug_of=lambda p: side[p["id"]]["slug"],
        society_of=lambda p: side[p["id"]]["society"],
        floor_number_of=lambda p: (side[p["id"]]["floor"] or {}).get("number"),
    )
    return A.build_aggregates(rows, plan, category, deps)


def check(segment: str, site: Path, out: Path, reuse: bool, ported: bool) -> dict:
    t0 = time.time()
    exp_path = out / f"{segment}.expected.json"
    if not (reuse and exp_path.exists()):
        run_oracle(segment, site, out)
    t1 = time.time()
    rows_doc = json.loads((out / f"{segment}.rows.json").read_text(encoding="utf8"))
    side = json.loads((out / f"{segment}.side.json").read_text(encoding="utf8"))
    expected = json.loads(exp_path.read_text(encoding="utf8"))
    got = python_side(rows_doc, side, CATEGORY[segment], ported)
    got = json.loads(json.dumps(got))  # same JSON normalisation as the stored docs
    res = {}
    for name in sorted(expected):
        d = diff(got.get(name), expected[name], f"/{name}")
        res[name] = d
    return {"segment": segment, "rows": len(rows_doc["rows"]), "diffs": res, "oracle_s": round(t1 - t0, 1), "python_s": round(time.time() - t1, 1),
            "sizes": {k: len(json.dumps(v, separators=(",", ":"))) for k, v in got.items()}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default=str(DEFAULT_SITE))
    ap.add_argument("--segments", default=",".join(CATEGORY))
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "aggpar"))
    ap.add_argument("--reuse", action="store_true", help="reuse oracle output already in --out")
    ap.add_argument("--ported", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    bad = 0
    for seg in a.segments.split(","):
        r = check(seg, Path(a.site), out, a.reuse, a.ported)
        n_bad = sum(1 for d in r["diffs"].values() if d)
        bad += n_bad
        print(f"{seg}: {r['rows']} rows, {len(r['diffs'])} aggregates, {'IDENTICAL' if not n_bad else str(n_bad) + ' DIFFER'} "
              f"(oracle {r['oracle_s']}s, python {r['python_s']}s) sizes={r['sizes']}")
        for name, d in r["diffs"].items():
            for line in d:
                print("   ", line)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
