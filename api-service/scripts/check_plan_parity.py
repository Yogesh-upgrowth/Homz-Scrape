"""Parity gate: app/siteplan (Python) vs the site's REAL TypeScript, per listing, field by field.

    python scripts/check_plan_parity.py [--site DIR] [--segments ggnSaleProperties,...] [--now ISO ...] [--limit N]

For every segment and every pinned `now` it
  1. runs scripts/ts_plan_oracle.js (the site's real sanitizeSegment, indexPlanFor, slugForProperty, listingSectorToken,
     sectorPriceContext, similarListings candidate loop, sort functions, sitemap rule, via scripts/ts_loader.js),
  2. runs app.siteplan.build.build_site_plan over the same feed rows,
  3. requires IDENTICAL values per listing for: pos, spos, slug, tail, sector, society, indexable, reasons (ordered),
     canonical_slug, posting_ids (ordered), project_record, price_ctx (numbers exactly), similar (ordered ids),
     in_sitemap; plus the hidden rows' sitemap membership and the segment order.
`--site` should be a read-only copy of the site at the commit being ported (the working tree may be edited
by other work): `git archive HEAD lib components app data | tar -x -C <dir>` + a node_modules junction.
Exit code 1 on any difference.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.siteplan.build import build_site_plan  # noqa: E402

FEED = ROOT.parent / "data" / "feed"
DEFAULT_SITE = Path(os.environ.get("HOMZ_SITE_DIR", r"C:\Users\MD INTEKHAB ALAM\Desktop\Yogesh\Homzrealtor-api"))
CATEGORY = {"ggnSaleProperties": "Sale", "ggnRentProperties": "Rent", "ggnCommercialProperties": "Commercial", "ggnPgProperties": "Pg"}
FIELDS = ["pos", "spos", "slug", "tail", "sector", "society", "society_slug", "indexable", "reasons", "canonical_slug", "posting_ids",
          "project_record", "price_ctx", "similar", "in_sitemap"]


def ts_oracle(segment: str, site: Path, now_iso: str, limit: int | None, stride: int = 1) -> dict:
    cmd = ["node", "--max-old-space-size=8192", str(ROOT / "scripts" / "ts_plan_oracle.js"),
           str(FEED / f"{segment}.json"), str(site), CATEGORY[segment], now_iso]
    if limit:
        cmd.append(str(limit))
    out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf8", check=True, timeout=7200,
                         env={**os.environ, "ORACLE_HEAVY_STRIDE": str(stride)})
    return json.loads(out.stdout)


def same(a, b) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return a == b


def check(segment: str, site: Path, now: datetime, limit: int | None, stride: int = 1) -> dict:
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    t0 = time.time()
    oracle = ts_oracle(segment, site, now_iso, limit, stride)
    t_ts = time.time() - t0
    rows = json.loads((FEED / f"{segment}.json").read_text(encoding="utf8"))["results"]
    if limit:
        rows = rows[:limit]
    t0 = time.time()
    built = build_site_plan(rows, CATEGORY[segment], now)
    t_py = time.time() - t0

    exp = oracle["rows"]
    got = {k: v for k, v in built.items() if not v.get("hidden")}
    diffs: dict[str, list] = {f: [] for f in FIELDS}
    missing = sorted(set(exp) - set(got))
    extra = sorted(set(got) - set(exp))
    for rid in exp.keys() & got.keys():
        e, g = exp[rid], got[rid]
        for f in FIELDS:
            ev, gv = e.get(f), g.get(f)
            if f == "posting_ids" and ev is None and gv is None:
                continue
            if f in ("price_ctx", "similar") and f not in e:
                continue  # sampled out (ORACLE_HEAVY_STRIDE)
            if not same(ev, gv):
                diffs[f].append((rid, ev, gv))
    hidden_ok = all(
        built.get(i, {}).get("hidden") is True and built[i].get("in_sitemap") is h["in_sitemap"] and built[i].get("slug") == h["slug"]
        for i, h in oracle["hidden"].items()
    ) and len([i for i, v in built.items() if v.get("hidden")]) == len(oracle["hidden"])
    order_ok = [r for r, _ in sorted(((i, v["pos"]) for i, v in got.items()), key=lambda x: x[1])] == oracle["order"]
    n = len(exp)
    summary = {
        "segment": segment, "now": now_iso, "listings": n, "ts_s": round(t_ts, 1), "py_s": round(t_py, 1),
        "missing": len(missing), "extra": len(extra), "hidden_ok": hidden_ok, "order_ok": order_ok,
        "field_diffs": {f: len(v) for f, v in diffs.items()},
        "indexable": sum(1 for v in exp.values() if v["indexable"]),
        "in_sitemap": sum(1 for v in exp.values() if v["in_sitemap"]),
        "heavy_checked": sum(1 for v in exp.values() if "price_ctx" in v),
    }
    summary["exact"] = not missing and not extra and hidden_ok and order_ok and all(len(v) == 0 for v in diffs.values())
    for f, v in diffs.items():
        for rid, ev, gv in v[:3]:
            print(f"    DIFF {f} {rid}\n      ts={json.dumps(ev)[:300]}\n      py={json.dumps(gv)[:300]}")
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default=str(DEFAULT_SITE))
    ap.add_argument("--segments", default=",".join(CATEGORY))
    ap.add_argument("--now", action="append", help="pinned ISO instant (repeatable); default 2026-12-01 and +40d, +200d")
    ap.add_argument("--heavy-stride", type=int, default=1, help="check price_ctx/similar on every Nth listing only (the TS is O(N) per listing)")
    ap.add_argument("--limit", type=int, help="only the first N feed rows (boundary tests)")
    args = ap.parse_args()
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    nows = [datetime.fromisoformat(n.replace("Z", "+00:00")) for n in args.now] if args.now else [
        base, base + timedelta(days=40), base + timedelta(days=200)]
    ok = True
    for seg in args.segments.split(","):
        for now in nows:
            s = check(seg, Path(args.site), now, args.limit, args.heavy_stride)
            print(json.dumps(s))
            ok = ok and s["exact"]
    print("PARITY:", "EXACT" if ok else "DIFFERENCES FOUND")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
