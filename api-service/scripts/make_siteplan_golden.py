"""Regenerate tests/fixtures/siteplan_golden.json: a small feed subset plus what the site's REAL TypeScript computes for it.

    python scripts/make_siteplan_golden.py --site <read-only site copy>

The subset is chosen to exercise every plan rule (duplicates and their representatives, near-copies,
project records, review/type-conflict rows, the hidden id, stale/expired sources, sector comparables), then
ts_plan_oracle.js is run over exactly that subset at two pinned instants. tests/test_siteplan.py compares the Python
port with this file offline (no node needed). Needs node and the site's node_modules.
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.siteplan.build import build_site_plan  # noqa: E402

FEED = ROOT.parent / "data" / "feed"
OUT = ROOT / "tests" / "fixtures" / "siteplan_golden.json"
BASE = datetime(2026, 12, 1, tzinfo=timezone.utc)
NOWS = [BASE, BASE + timedelta(days=200)]
SEGMENTS = {"Sale": "ggnSaleProperties", "Rent": "ggnRentProperties"}


def pick(category: str, rows: list[dict], quota: dict[str, int]) -> list[dict]:
    plan = build_site_plan(rows, category, BASE)
    rng = random.Random(7)
    by_id = {r["id"]: r for r in rows}
    chosen: dict[str, None] = {}

    def add(i: str) -> None:
        if i in by_id:
            chosen.setdefault(i, None)

    reps = [i for i, s in plan.items() if s.get("posting_ids")]
    rng.shuffle(reps)
    for i in reps[: quota["clusters"]]:
        for m in plan[i]["posting_ids"]:
            add(m)
    for reason in ("near-copy", "review", "type-conflict", "project-record", "implausible-price", "location", "removed"):
        ids = [i for i, s in plan.items() if reason in s.get("reasons", [])]
        rng.shuffle(ids)
        for i in ids[: quota.get(reason, 12)]:
            add(i)
    for i, s in plan.items():  # near-copy mates: same society|beds|area|price as a near-copy row
        if "near-copy" in s.get("reasons", []):
            r = by_id[i]
            for j, o in by_id.items():
                if o.get("bedrooms") == r.get("bedrooms") and o.get("areaValue") == r.get("areaValue") and o.get("priceValue") == r.get("priceValue") and o.get("rentMonthly") == r.get("rentMonthly") and plan.get(j, {}).get("society") == s.get("society"):
                    add(j)
    sectors = [s["sector"] for i, s in plan.items() if i in chosen and s.get("sector")]
    pool = [i for i, s in plan.items() if s.get("sector") in set(sectors[:6]) and i not in chosen]
    rng.shuffle(pool)
    for i in pool[: quota["fill"]]:
        add(i)
    if "squareyards:10581254" in by_id:
        add("squareyards:10581254")
    return [r for r in rows if r["id"] in chosen]  # keep feed order


def oracle(rows: list[dict], category: str, site: str, now: datetime) -> dict:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf8") as f:
        json.dump({"results": rows}, f, ensure_ascii=False)
    out = subprocess.run(["node", str(ROOT / "scripts" / "ts_plan_oracle.js"), f.name, site, category, now.strftime("%Y-%m-%dT%H:%M:%SZ")],
                         capture_output=True, text=True, encoding="utf8", check=True)
    return json.loads(out.stdout)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", required=True)
    args = ap.parse_args()
    data: dict = {"nows": [n.strftime("%Y-%m-%dT%H:%M:%SZ") for n in NOWS], "segments": {}}
    for cat, seg in SEGMENTS.items():
        rows = json.loads((FEED / f"{seg}.json").read_text(encoding="utf8"))["results"]
        sub = pick(cat, rows, {"clusters": 25, "fill": 60})
        data["segments"][cat] = {"rows": sub, "expected": [oracle(sub, cat, args.site, n) for n in NOWS]}
        print(cat, len(sub), "rows")
    OUT.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
    print("wrote", OUT, OUT.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
