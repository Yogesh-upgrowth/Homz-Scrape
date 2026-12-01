"""Parity gate for the filtered listing view: the ids the stored `site.f` Mongo query returns must equal the ids the
site's REAL filterProperties() keeps, in the same (sorted) order, for a battery of filter sets on every segment.

    python scripts/check_filter_parity.py --uri mongodb://127.0.0.1:27099 --database homz_site [--site <Homzrealtor dir>]

Reads a LOCAL mongod (never pass an Atlas URI) whose documents carry `site.f` (backfill_site_plan.py) and, for the
sector / corridor / locality sets, site.sector / site.corridor / site.locality (backfill_site_aggregates.py
--with-location). Writes nothing to Mongo.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from _common import raw_client  # noqa: E402

from app.siteplan import filterkeys as FK  # noqa: E402

DEFAULT_SITE = Path(r"C:\Users\MD INTEKHAB ALAM\Desktop\Yogesh\Homzrealtor-api")
FEED = ROOT.parent / "data" / "feed"
SEGMENTS = {"ggnSaleProperties": ("Sale", "sale", ["sale", "resale", "new_launch", "project"]),
            "ggnRentProperties": ("Rent", "rent", ["rent"]),
            "ggnCommercialProperties": ("Commercial", "commercial", None),
            "ggnPgProperties": ("Pg", "pg", None)}


def to_params(f: dict) -> dict:
    """The site filter object -> the endpoint query parameters (golf/investmentGrade booleans become "1")."""
    raw = {("type" if k == "propertyType" else k): ("1" if v is True else v) for k, v in f.items() if v is not False}
    return FK.normalise(raw)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uri", required=True)
    ap.add_argument("--database", required=True)
    ap.add_argument("--site", default=str(DEFAULT_SITE))
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "filterpar"))
    a = ap.parse_args()
    if "mongodb+srv" in a.uri or "mongodb.net" in a.uri:
        raise SystemExit("refusing: this gate reads a LOCAL mongod only")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    db = raw_client(a.uri)[a.database]
    from app.config import Settings
    from app.params import listing_types_for

    settings = Settings.from_env()
    bad = 0
    for seg, (category, slug, _types) in SEGMENTS.items():
        exp_path = out / f"{seg}.json"
        subprocess.run(["node", "--max-old-space-size=4000", str(ROOT / "scripts" / "ts_filter_oracle.js"), str(FEED / f"{seg}.json"),
                        category, a.site, str(exp_path)], check=True, capture_output=True, text=True, timeout=900)
        expected = json.loads(exp_path.read_text(encoding="utf8"))
        base = {"is_active": True, "city": {"$in": list(settings.published_cities)},
                "listing_type": {"$in": listing_types_for(slug)}, "site.spos": {"$gte": 0}}
        n_ok = n_bad = n_empty = 0
        for case in expected["sets"]:
            params = to_params(case["filters"])
            problem = FK.valid(params)
            cond = None if problem else FK.mongo_filter(category, params)
            if problem:
                got = None  # the endpoint answers 400 (the site would match nothing or ignore it; documented)
            elif cond is None:
                got = []
            else:
                docs = db["properties"].find({**base, **cond}, {"_id": 1}).sort([("site.spos", 1)])
                got = [d["_id"] for d in docs]
            want = case["ids"]
            if got is None:
                if want and not problem:
                    n_bad += 1
                continue
            if got == want:
                n_ok += 1
                n_empty += 0 if want else 1
            else:
                n_bad += 1
                print(f"   DIFF {seg} {case['filters']}: mongo {len(got)} ids vs real filterProperties {len(want)}")
        total_docs = db["properties"].count_documents(base)
        print(f"{seg}: {len(expected['sets'])} filter sets, identical {n_ok} ({n_empty} empty results), differences {n_bad}; "
              f"sorted segment {expected['total']} rows, {total_docs} docs with site.spos")
        bad += n_bad
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
