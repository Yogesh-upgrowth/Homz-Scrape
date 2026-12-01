"""Post-scrape step: precompute the site's whole-segment aggregates into `site_aggregates`.

    python scripts/backfill_site_aggregates.py                  # DRY RUN: builds everything, shows what would change
    HOMZ_ALLOW_WRITES=1 python scripts/backfill_site_aggregates.py --apply   # owner only

Same pattern as backfill_display_rank.py: dry-run default, `--apply` needs HOMZ_ALLOW_WRITES=1, only
documents whose payload differs are written, nothing else in the database is touched. It reads the
served properties documents (read-only wrapper), rebuilds the exporter's feed rows in feed order,
runs the site's sanitizeSegment port, builds the sitemap's index plan with the plan port, and calls
app.siteplan.aggregates.build_aggregates (parity-gated against the site's TS by
scripts/check_aggregate_parity.py).

--with-comparison additionally stores `site.comparison` (the unit page's comparison block, see
app/siteplan/comparison.py; parity-gated by scripts/check_comparison_parity.py) on each Sale/Rent
document that already has `site.pos`.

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
from app.main import _json_default  # noqa: E402
from app.catalog import property_filter  # noqa: E402
from app.config import Settings  # noqa: E402
from app.localenv import mask_uri  # noqa: E402
from app.params import ListQuery  # noqa: E402
from app.writeguard import add_apply_flag, require_apply_allowed  # noqa: E402

CATEGORIES = {"sale": "Sale", "rent": "Rent", "commercial": "Commercial", "pg": "Pg"}
COLLECTION = "site_aggregates"
VERSION = 1
BATCH = 500


def segment_rows(docs: list[dict]) -> list[dict]:
    """Feed rows of one category in FEED order: snapshotted rows by feed_pos, then later rows by _id
    (the order /export serves and the site reads today)."""
    docs = sorted(docs, key=lambda d: (d.get("feed_pos") is None, d.get("feed_pos") or 0, d["_id"]))
    # the site reads rows as JSON (Decimal -> number), exactly like the API response
    return [json.loads(json.dumps(r, default=_json_default)) for d in docs if (r := mapping.property_row(d))]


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
    out = A.build_aggregates(sanitized, plan, category, deps)
    if category == "Sale":
        out["sector_psf"] = sector_psf(sanitized)
    return out


PSF_TYPES = ("apartment", "builder_floor", "penthouse")


def sector_psf(sanitized: list[dict]) -> dict:
    """{sector token: {n, median}}: count and median of the rounded sale price per sq ft over the sector's page
    segment rows (hidden dropped), as lib/listings/projectMarket.ts computes it from `sectorSale`
    (psfOf, median incl. Math.round on an even count). Replaces the sector's rows in getProjectMarket."""
    from app.siteplan.aggregates import HIDDEN_LISTING_IDS
    from app.siteplan.location import listing_sector_token
    from app.siteplan.textutil import js_round

    def positive(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf") and v > 0 else None

    by_sector: dict[str, list[int]] = {}
    for p in sanitized:
        if (p.get("id") or "") in HIDDEN_LISTING_IDS:
            continue
        token = listing_sector_token(p)
        price, area = positive(p.get("priceValue")), positive(p.get("areaValue"))
        if token is None or not (price and area and str(p.get("propertyType")) in PSF_TYPES):
            continue
        by_sector.setdefault(token, []).append(js_round(price / area))
    out = {}
    for token, vals in by_sector.items():
        vals.sort()
        mid = len(vals) // 2
        out[token] = {"n": len(vals), "median": vals[mid] if len(vals) % 2 else js_round((vals[mid - 1] + vals[mid]) / 2)}
    return out


def _plain(v):
    """JSON-shaped copy; integral floats become ints (JS has one number type: 25000.0 is 25000)."""
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    if isinstance(v, float) and v.is_integer() and abs(v) < 2**53:
        return int(v)
    return v


def comparisons_for(raw_rows: list[dict], raw_other_rows: list[dict], category: str) -> dict[str, dict]:
    """{listing id: unit comparison} for every served listing of a Sale/Rent segment (feed rows in feed
    order, NOT yet sanitised; the opposite side's rows are needed for the rent/yield sentence)."""
    from app.siteplan import comparison as C
    from app.siteplan import pricectx as PC
    from app.siteplan import sanitize as SZ
    from app.siteplan import slug as SL
    from app.siteplan import unitfacts as UF
    from app.siteplan.aggregates import HIDDEN_LISTING_IDS
    from app.siteplan.location import listing_sector_token

    if category not in ("Sale", "Rent"):
        return {}
    prep = lambda rows: [p for p in (SZ.sanitize_listing(r) for r in rows) if (p.get("id") or "") not in HIDDEN_LISTING_IDS]  # noqa: E731
    rows, other = prep(raw_rows), prep(raw_other_rows)
    facts: dict[int, dict] = {}

    def facts_of(p: dict) -> dict:
        k = id(p)
        if k not in facts:
            facts[k] = UF.unit_facts(p)
        return facts[k]

    ctxs = PC.price_contexts(rows, [listing_sector_token(p) for p in rows])
    res = C.build_segment_comparisons(
        rows, other, category, facts_of=facts_of, floor_label=UF.floor_label,
        society_of=SL.extract_project_name, price_contexts=ctxs,
    )
    return {p["id"]: c for p, c in zip(rows, res) if p.get("id")}


def stored_form(agg_id: str, payload: dict, now: datetime) -> dict:
    return {"_id": agg_id, "data": _plain(json.loads(json.dumps(payload))), "v": VERSION, "updated_at": now}


def differs(old: dict | None, new: dict) -> bool:
    if old is None:
        return True
    strip = lambda d: {k: v for k, v in d.items() if k != "updated_at"}  # noqa: E731
    return json.loads(json.dumps(strip(old), default=str)) != json.loads(json.dumps(strip(new), default=str))


SITE_PROJECTION = {**mapping.PROPERTY_PROJECTION, "site.pos": 1, "site.comparison": 1,
                   "site.corridor": 1, "site.locality": 1}


def _load(db, slug: str, limit: int | None):
    flt = property_filter(slug, ListQuery(), Settings())
    cursor = db["properties"].find(flt, SITE_PROJECTION, max_time_ms=120000)
    docs = list(cursor.limit(limit) if limit else cursor)
    return docs, segment_rows(docs)


def _write_location(docs: list[dict], rows: list[dict], raw_db, apply: bool) -> dict:
    """site.corridor / site.locality (listingCorridorSlug, listingLocalitySlug on the sanitised row) so the
    API can serve a corridor or locality hub's rows as an indexed slice. Dot-path $set: other site fields
    are never touched; docs without site.pos (no plan yet) are skipped."""
    from app.siteplan import sanitize as SZ
    from app.siteplan.aggregates import HIDDEN_LISTING_IDS
    from app.siteplan.location import listing_corridor_slug, listing_locality_slug

    stored = {d["_id"]: d for d in docs}
    updates, no_plan = [], 0
    for r in rows:
        if (r.get("id") or "") in HIDDEN_LISTING_IDS:
            continue
        p = SZ.sanitize_listing(r)
        d = stored.get(r.get("id"))
        if d is None or (d.get("site") or {}).get("pos") is None:
            no_plan += 1
            continue
        want = {"site.corridor": listing_corridor_slug(p), "site.locality": listing_locality_slug(p)}
        have = d.get("site") or {}
        if have.get("corridor") != want["site.corridor"] or have.get("locality") != want["site.locality"]:
            updates.append((r["id"], want))
    if apply and updates:
        from pymongo import UpdateOne

        for i in range(0, len(updates), BATCH):
            raw_db["properties"].bulk_write([UpdateOne({"_id": rid}, {"$set": w}) for rid, w in updates[i : i + BATCH]], ordered=False)
    return {"to_write": len(updates), "skipped_no_site_plan": no_plan}


def run(db, *, raw_db=None, apply: bool = False, categories=tuple(CATEGORIES), now: datetime | None = None,
        limit: int | None = None, with_comparison: bool = False, with_location: bool = False) -> dict:
    now = now or datetime.now(timezone.utc)
    out: dict = {}
    loaded: dict = {}
    get = lambda slug: loaded.setdefault(slug, _load(db, slug, limit))  # noqa: E731
    for slug in categories:
        category = CATEGORIES[slug]
        docs, rows = get(slug)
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
        if with_location:
            out[slug]["location"] = _write_location(docs, rows, raw_db, apply)
        if with_comparison and category in ("Sale", "Rent"):
            other = "rent" if slug == "sale" else "sale"
            comps = comparisons_for(rows, get(other)[1], category)
            stored = {d["_id"]: d for d in docs}
            updates, no_plan = [], 0
            for rid, c in comps.items():
                d = stored.get(rid)
                if d is None or (d.get("site") or {}).get("pos") is None:
                    no_plan += 1  # site plan not stored for this doc yet: run backfill_site_plan.py first
                    continue
                c = _plain(json.loads(json.dumps(c)))
                if (d.get("site") or {}).get("comparison") != c:
                    updates.append((rid, c))
            if apply and updates:
                from pymongo import UpdateOne

                for i in range(0, len(updates), BATCH):
                    raw_db["properties"].bulk_write(
                        [UpdateOne({"_id": rid}, {"$set": {"site.comparison": c}}) for rid, c in updates[i : i + BATCH]], ordered=False)
            out[slug]["comparison"] = {"computed": len(comps), "to_write": len(updates), "skipped_no_site_plan": no_plan}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uri")
    ap.add_argument("--database")
    ap.add_argument("--categories", default=",".join(CATEGORIES))
    ap.add_argument("--limit", type=int, help="scan at most N documents per category (testing)")
    ap.add_argument("--with-comparison", action="store_true",
                    help="also store each Sale/Rent listing's unit comparison block as site.comparison "
                         "(~1 KB per listing; only on docs that already have site.pos from backfill_site_plan.py)")
    ap.add_argument("--with-location", action="store_true",
                    help="also store site.corridor and site.locality (indexed-slice keys for corridor and locality hubs)")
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
    summary = run(ro[dbname], raw_db=raw_db, apply=apply, categories=tuple(args.categories.split(",")), limit=args.limit,
                  with_comparison=args.with_comparison, with_location=args.with_location)
    for slug, s in summary.items():
        print(f"  {slug}: rows={s['rows']} docs={s['docs']} {'written' if apply else 'would write'}={s['to_write']} bytes={s['bytes']}")
        if "location" in s:
            print(f"    location: {s['location']}")
        if "comparison" in s:
            print(f"    comparison: {s['comparison']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
