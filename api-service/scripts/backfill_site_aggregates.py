"""Post-scrape step: precompute the site's whole-segment aggregates into `site_aggregates`.

    python scripts/backfill_site_aggregates.py                  # DRY RUN: builds everything, shows what would change
    HOMZ_ALLOW_WRITES=1 python scripts/backfill_site_aggregates.py --apply   # owner only

Same pattern as backfill_display_rank.py: dry-run default, `--apply` needs HOMZ_ALLOW_WRITES=1, only
documents whose payload differs are written, nothing else in the database is touched. It reads the
served properties documents (read-only wrapper), rebuilds the exporter's feed rows in feed order,
runs the site's sanitizeSegment port, builds the sitemap's index plan with the plan port, and calls
app.siteplan.aggregates.build_aggregates (parity-gated against the site's TS by
scripts/check_aggregate_parity.py).

Run it AFTER scripts/backfill_site_plan.py (same sanitised rows and plan), after display_rank and the
feed snapshot: ensure_indexes -> backfill_display_rank (+ --feed-snapshot once) -> backfill_site_plan
-> backfill_site_aggregates.

Stored docs (collection `site_aggregates`, `_id` = "properties:<sale|rent|commercial|pg>:<name>"):
  facets, meta, sector_counts, corridor_counts, locality_counts, location_hubs, sitemap, city_cuts
each {_id, data: <payload>, v: 1, updated_at}. `updated_at` is not part of the comparison.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from _common import connect_readonly, raw_client, resolve_uri  # noqa: E402

from app import mapping  # noqa: E402
from app.catalog import property_filter  # noqa: E402
from app.config import Settings  # noqa: E402
from app.localenv import mask_uri  # noqa: E402
from app.params import ListQuery  # noqa: E402
from app.writeguard import add_apply_flag, require_apply_allowed  # noqa: E402

CATEGORIES = {"sale": "Sale", "rent": "Rent", "commercial": "Commercial", "pg": "Pg"}
COLLECTION = "site_aggregates"
VERSION = 1


def segment_rows(docs: list[dict]) -> list[dict]:
    """Feed rows of one category in FEED order: snapshotted rows by feed_pos, then later rows by _id
    (the order /export serves and the site reads today)."""
    docs = sorted(docs, key=lambda d: (d.get("feed_pos") is None, d.get("feed_pos") or 0, d["_id"]))
    return [r for d in docs if (r := mapping.property_row(d))]


def build_for_category(rows: list[dict], category: str, now: datetime) -> dict:
    """rows: feed rows in feed order (NOT yet sanitised). Returns {aggregate name: payload}."""
    from app.siteplan import aggregates as A
    from app.siteplan import plan as P
    from app.siteplan import review as RV
    from app.siteplan import sanitize as SZ
    from app.siteplan import slug as SL
    from app.siteplan import unitfacts as UF

    year = now.year
    now_ms = int(now.timestamp() * 1000)
    sanitized = [SZ.sanitize_listing(r) for r in rows]
    titled = [p for p in sanitized if p.get("title")]
    plan = P.build_index_plan(titled, category, now_ms, year)
    furn: dict[int, object] = {}

    def furnishing_of(p: dict):
        k = id(p)
        if k not in furn:
            furn[k] = UF.unit_facts(p).get("furnishing")
        return furn[k]

    def floor_number_of(p: dict):
        f = UF.unit_facts(p).get("floor")
        return f.get("number") if f else None

    deps = A.Deps(
        furnishing_of=furnishing_of,
        review_ok=lambda p: RV.review_indexable(p, year),
        slug_of=SL.slug_for_property,
        society_of=SL.extract_project_name,
        floor_number_of=floor_number_of,
    )
    return A.build_aggregates(sanitized, plan, category, deps)


def _plain(v):
    """JSON-shaped copy; integral floats become ints (JS has one number type: 25000.0 is 25000)."""
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    if isinstance(v, float) and v.is_integer() and abs(v) < 2**53:
        return int(v)
    return v


def stored_form(agg_id: str, payload: dict, now: datetime) -> dict:
    return {"_id": agg_id, "data": _plain(json.loads(json.dumps(payload))), "v": VERSION, "updated_at": now}


def differs(old: dict | None, new: dict) -> bool:
    if old is None:
        return True
    strip = lambda d: {k: v for k, v in d.items() if k != "updated_at"}  # noqa: E731
    return json.loads(json.dumps(strip(old), default=str)) != json.loads(json.dumps(strip(new), default=str))


def run(db, *, raw_db=None, apply: bool = False, categories=tuple(CATEGORIES), now: datetime | None = None,
        limit: int | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    settings = Settings()
    out: dict = {}
    for slug in categories:
        category = CATEGORIES[slug]
        flt = property_filter(slug, ListQuery(), settings)
        cursor = db["properties"].find(flt, mapping.PROPERTY_PROJECTION, max_time_ms=120000)
        docs = list(cursor.limit(limit) if limit else cursor)
        rows = segment_rows(docs)
        aggs = build_for_category(rows, category, now)
        changed, sizes = [], {}
        for name, payload in aggs.items():
            doc = stored_form(f"properties:{slug}:{name}", payload, now)
            sizes[name] = len(json.dumps(payload, separators=(",", ":")))
            old = db[COLLECTION].find_one({"_id": doc["_id"]})
            if differs(old, doc):
                changed.append(doc)
        if apply and changed:
            from pymongo import ReplaceOne

            raw_db[COLLECTION].bulk_write([ReplaceOne({"_id": d["_id"]}, d, upsert=True) for d in changed], ordered=False)
        out[slug] = {"rows": len(rows), "docs": len(aggs), "to_write": len(changed), "bytes": sizes}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uri")
    ap.add_argument("--database")
    ap.add_argument("--categories", default=",".join(CATEGORIES))
    ap.add_argument("--limit", type=int, help="scan at most N documents per category (testing)")
    add_apply_flag(ap)
    args = ap.parse_args()
    apply = require_apply_allowed(args)
    uri = resolve_uri(args.uri)
    dbname = args.database or os.environ.get("HOMZ_MONGODB_DATABASE", "homz")
    ro, error = connect_readonly(uri)
    print(f"== backfill_site_aggregates [{'APPLY' if apply else 'DRY RUN (no writes)'}] db={dbname} uri={mask_uri(uri)}")
    if ro is None:
        print(f"!! cannot connect: {error}")
        return 1
    raw_db = raw_client(uri)[dbname] if apply else None
    summary = run(ro[dbname], raw_db=raw_db, apply=apply, categories=tuple(args.categories.split(",")), limit=args.limit)
    for slug, s in summary.items():
        print(f"  {slug}: rows={s['rows']} docs={s['docs']} {'written' if apply else 'would write'}={s['to_write']} bytes={s['bytes']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
