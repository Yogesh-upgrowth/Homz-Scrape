"""Load the exported feed into a LOCAL mongod as warehouse-shaped documents (benchmarks / explain).

    python scripts/load_local_mongo.py --uri mongodb://127.0.0.1:27099 --db homz_bench [--indexes] [--pad-bytes 4000]

SAFETY: refuses any URI that is not 127.0.0.1/localhost, so it can never touch Atlas. The documents
are synthetic reconstructions of feed rows (tests/feedfixtures.py), not Atlas data; `--pad-bytes`
adds filler under `raw` to approximate the real ~8 KB document size, since the feed rows we
reverse from are smaller than the warehouse documents.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))

import feedfixtures as FX  # noqa: E402

from app.indexes import INDEXES  # noqa: E402
from app.writeguard import is_local_uri  # noqa: E402

FEED = ROOT.parent / "data" / "feed"


def rows(seg: str) -> list[dict]:
    return json.loads((FEED / f"{seg}.json").read_text(encoding="utf8"))["results"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uri", required=True)
    ap.add_argument("--db", default="homz_bench")
    ap.add_argument("--pad-bytes", type=int, default=4000)
    ap.add_argument("--indexes", action="store_true", help="also create the api indexes (local only)")
    ap.add_argument("--no-rank", action="store_true", help="omit display_rank / feed_kind / feed_pos (then run backfill_display_rank.py --feed-snapshot ...)")
    args = ap.parse_args()
    if not is_local_uri(args.uri):
        print("REFUSED: load_local_mongo only writes to a local mongod (127.0.0.1 / localhost).")
        return 2
    from pymongo import IndexModel, MongoClient

    db = MongoClient(args.uri, serverSelectionTimeoutMS=5000)[args.db]
    for c in ("properties", "projects"):
        db[c].drop()
    pad = {"pad": "x" * args.pad_bytes} if args.pad_bytes else {}
    n = 0
    for seg in ("ggnSaleProperties", "ggnRentProperties", "ggnCommercialProperties", "ggnPgProperties"):
        batch = []
        seg_rows = rows(seg)
        for pos, r in enumerate(seg_rows):
            d = FX.property_doc(r, with_rank=not args.no_rank, feed_pos=None if args.no_rank else pos)
            d["raw"] = dict(pad)
            batch.append(d)
            if len(batch) >= 400:
                db["properties"].insert_many(batch, ordered=False)
                n += len(batch)
                batch = []
        if batch:
            db["properties"].insert_many(batch, ordered=False)
            n += len(batch)
        del seg_rows
    m = 0
    for seg, kind in (("ggnResidentialProjects", "residential"), ("ggnCommercialProjects", "commercial")):
        batch = []
        for r in rows(seg):
            d = FX.project_doc(r, kind, with_rank=not args.no_rank)
            d["raw"] = dict(pad)
            batch.append(d)
        db["projects"].insert_many(batch, ordered=False)
        m += len(batch)
    print(f"loaded properties={n} projects={m} into {args.db}")
    if args.indexes:
        for coll, name, key, _ in INDEXES:
            db[coll].create_indexes([IndexModel(key, name=name)])
        print(f"created {len(INDEXES)} indexes")
    stats = db.command("dbStats")
    print(f"dataSize={stats['dataSize'] / 1e6:.0f}MB storageSize={stats['storageSize'] / 1e6:.0f}MB indexSize={stats['indexSize'] / 1e6:.0f}MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
