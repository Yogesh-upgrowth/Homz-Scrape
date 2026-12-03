"""Cut a small, diverse, committed sample out of data/feed/*.json for offline tests.

    python scripts/make_fixture_sample.py [--per-segment 60]

Output: tests/fixtures/feed_sample.json (same row shape as the feed). Selection is
deterministic: the first rows that exercise each interesting trait (RERA, ranges,
interior images, master plan, landmarks, no images, magicbricks/squareyards), then a
seeded random fill.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FEED = ROOT.parent / "data" / "feed"
OUT = ROOT / "tests" / "fixtures" / "feed_sample.json"
SEGMENTS = {
    "sale": "ggnSaleProperties", "rent": "ggnRentProperties", "commercial": "ggnCommercialProperties",
    "pg": "ggnPgProperties", "residential": "ggnResidentialProjects", "commercial_projects": "ggnCommercialProjects",
}


def traits(row: dict) -> list[str]:
    t = []
    if row.get("reraId"):
        t.append("rera")
    if " - " in str(row.get("price", "")):
        t.append("range")
    if row.get("interiorImages"):
        t.append("interior")
    if row.get("masterPlan"):
        t.append("masterplan")
    if row.get("landmarks"):
        t.append("landmarks")
    if not row.get("images"):
        t.append("noimg")
    if str(row.get("id", "")).startswith("magicbricks"):
        t.append("mb")
    if str(row.get("id", "")).startswith("squareyards"):
        t.append("sy")
    if row.get("reraStatus") in ("lapsed", "unverified"):
        t.append("rera-" + row["reraStatus"])
    return t


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-segment", type=int, default=60)
    n = ap.parse_args().per_segment
    rng = random.Random(42)
    sample: dict[str, list] = {}
    for key, seg in SEGMENTS.items():
        rows = json.loads((FEED / f"{seg}.json").read_text(encoding="utf8"))["results"]
        chosen: dict[int, dict] = {}
        seen: set[str] = set()
        for i, r in enumerate(rows):
            for tr in traits(r):
                if tr not in seen:
                    seen.add(tr)
                    chosen[i] = r
        pool = [i for i in range(len(rows)) if i not in chosen]
        rng.shuffle(pool)
        for i in pool[: max(0, n - len(chosen))]:
            chosen[i] = rows[i]
        sample[key] = [chosen[i] for i in sorted(chosen)]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(sample, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
    print(OUT, {k: len(v) for k, v in sample.items()}, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
