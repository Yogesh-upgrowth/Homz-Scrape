"""Full-feed record parity (offline): every exported feed row -> warehouse-shaped doc -> API mapping -> compare.

    python scripts/check_feed_roundtrip.py

Reports, per segment, how many rows reproduce EXACTLY, and which fields differ for the rest. A
difference here is either a fixture-reversal limit (the reverse mapping from display strings is
lossy for rare shapes) or a real mapping bug; the printed examples tell which.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import feedfixtures as FX  # noqa: E402

from app import mapping  # noqa: E402

FEED = ROOT.parent / "data" / "feed"


def main() -> int:
    worst = 0.0
    for seg, kind in (("ggnSaleProperties", None), ("ggnRentProperties", None), ("ggnCommercialProperties", None),
                      ("ggnPgProperties", None), ("ggnResidentialProjects", "residential"), ("ggnCommercialProjects", "commercial")):
        rows = json.loads((FEED / f"{seg}.json").read_text(encoding="utf8"))["results"]
        same, fields, examples = 0, Counter(), {}
        for r in rows:
            if kind is None:
                out = mapping.property_row(FX.property_doc(r))
            else:
                out = mapping.project_row(FX.project_doc(r, kind))
                out = {k: v for k, v in out.items() if k != "id"} if out else None
            if out == r:
                same += 1
                continue
            if out is None:
                fields["<none>"] += 1
                continue
            for k in r:
                if r[k] != out.get(k):
                    fields[k] += 1
                    examples.setdefault(k, (r.get("id") or r.get("projectTitle"), str(r[k])[:70], str(out.get(k))[:70]))
        pct = 100 * same / max(len(rows), 1)
        worst = max(worst, 100 - pct)
        print(f"{seg}: rows={len(rows)} identical={same} ({pct:.2f}%) differing_fields={dict(fields)}")
        for k, v in examples.items():
            print(f"    e.g. {k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
