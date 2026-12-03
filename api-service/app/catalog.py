"""Query layer: turns validated parameters into Mongo queries (projection + is_active on every one).

Field names verified against the scraper's write path (db/repository.py):
`city`, `listing_type` (the *category*; `segment` is a price band, not sale/rent),
`property_type`, `price`, `rent_monthly`, `bedrooms`, `sector`, `locality`,
`is_active`, `canonical_id`, `scraped_at`, `last_seen_at`; projects use `status`,
`city`, `sector`, `scraped_at`. `display_rank` / `feed_kind` are the stored
fields written by scripts/backfill_display_rank.py (0 = not served).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from app import mapping
from app.config import Settings
from app.db import PROJECTS, PROPERTIES, Gateway
from app.errors import ApiError
from app.params import ListQuery, listing_types_for
from app.rank import rank_for_listing_row, rank_for_project_row
from app.vendor import listings_feed as LF

RANK_SORT = [("display_rank", -1), ("_id", 1)]

PROPERTY_CARD_PROJECTION: dict[str, int] = {
    **{k: 1 for k in (
        "source", "source_id", "listing_url", "title", "project_name", "listing_type",
        "property_type", "is_commercial", "configuration", "bedrooms", "price", "price_max",
        "rent_monthly", "area_sqft", "location", "rera_number", "rera_valid_upto",
        "rera_registered_with", "possession_status", "scraped_at", "last_seen_at",
        "first_seen_at", "is_active", "delisted_at",
    )},
    "images.url": 1, "images.blob_url": 1,
}
PROJECT_CARD_PROJECTION: dict[str, int] = {
    **{k: 1 for k in (
        "source", "source_id", "project_url", "name", "builder_name", "location", "status",
        "possession_date", "rera_number", "price_min", "price_max", "configurations",
        "rera_valid_upto", "rera_registered_with", "scraped_at", "last_seen_at",
        "first_seen_at", "is_active", "delisted_at",
    )},
    "images.url": 1, "images.blob_url": 1,
}


def _cities(settings: Settings, requested: str | None) -> list[str]:
    allowed = list(settings.published_cities)
    if requested is None:
        return allowed
    return [requested] if requested in allowed else []


def property_filter(category: str, q: ListQuery, settings: Settings, *, ranked: bool = True) -> dict[str, Any]:
    flt: dict[str, Any] = {
        "is_active": True,
        "city": {"$in": _cities(settings, q.city)},
        "listing_type": {"$in": listing_types_for(category)},
    }
    if ranked:
        flt["display_rank"] = {"$gt": 0}  # published + canonical only
    else:
        flt["canonical_id"] = None
    if q.sector:
        flt["sector"] = q.sector
    if q.locality:
        flt["locality"] = {"$regex": f"^{re.escape(q.locality)}$", "$options": "i"}
    if q.type:
        flt["property_type"] = q.type
    if q.bedrooms:
        m = re.match(r"^(\d+)(\+|rk)?$", q.bedrooms)
        n, suffix = int(m.group(1)), m.group(2)
        if suffix == "+":
            flt["bedrooms"] = {"$gte": n}
        elif suffix == "rk":
            flt["bedrooms"] = n
            flt["configuration"] = {"$regex": r"\brk\b", "$options": "i"}
        else:
            flt["bedrooms"] = n
    price_field = "rent_monthly" if category == "rent" else "price"
    if q.min_price is not None or q.max_price is not None:
        rng: dict[str, Any] = {}
        if q.min_price is not None:
            rng["$gte"] = q.min_price
        if q.max_price is not None:
            rng["$lt"] = q.max_price + 1
        flt[price_field] = rng
    return flt


def property_sort(category: str, q: ListQuery) -> list[tuple[str, int]]:
    price_field = "rent_monthly" if category == "rent" else "price"
    return {
        "rank": RANK_SORT,
        "price_asc": [(price_field, 1), ("_id", 1)],
        "price_desc": [(price_field, -1), ("_id", 1)],
        "newest": [("scraped_at", -1), ("_id", 1)],
    }[q.sort]


# Legacy SquareYards project documents predate the `is_active` field. The feed exporter treats a missing
# value as active (`$ne: False`), so project queries must too, or those pages would 404 (DECISIONS_NEEDED #21).
PROJECT_ACTIVE: dict[str, Any] = {"$ne": False}


def project_filter(kind: str, q: ListQuery, settings: Settings, *, ranked: bool = True) -> dict[str, Any]:
    flt: dict[str, Any] = {"is_active": PROJECT_ACTIVE, "city": {"$in": _cities(settings, q.city)}}
    if ranked:
        flt["display_rank"] = {"$gt": 0}
        flt["feed_kind"] = kind
    if q.sector:
        flt["sector"] = q.sector
    if q.status:
        flt["status"] = q.status
    return flt


class Catalog:
    def __init__(self, gw: Gateway, settings: Settings):
        self.gw = gw
        self.s = settings
        self._rank_ready: dict[str, bool] = {}

    # ------------------------------------------------------------------ detail
    async def property_detail(self, category: str, doc_id: str) -> dict[str, Any]:
        doc = await self.gw.find_one(
            PROPERTIES, {"_id": doc_id, "is_active": True, "city": {"$in": list(self.s.published_cities)}},
            mapping.PROPERTY_PROJECTION,
        )
        if doc is None or mapping.property_category(doc) != _cat_name(category):
            raise ApiError(404, "NOT_FOUND", "Property not found")
        row = mapping.property_row(doc)
        if row is None:
            raise ApiError(404, "NOT_FOUND", "Property not found")
        return row

    async def project_detail(self, kind: str, doc_id: str) -> dict[str, Any]:
        doc = await self.gw.find_one(
            PROJECTS, {"_id": doc_id, "is_active": PROJECT_ACTIVE, "city": {"$in": list(self.s.published_cities)}},
            mapping.PROJECT_PROJECTION,
        )
        if doc is None:
            raise ApiError(404, "NOT_FOUND", "Project not found")
        record = mapping.project_record(doc)
        if record is None or mapping.project_kind(record) != kind:
            raise ApiError(404, "NOT_FOUND", "Project not found")
        row = mapping.project_row(doc)
        if row is None:
            raise ApiError(404, "NOT_FOUND", "Project not found")
        return row

    # ------------------------------------------------------------------ lists
    async def _has_rank(self, collection: str, base: dict[str, Any]) -> bool:
        """Cheap one-time probe: does this collection carry a stored display_rank?"""
        if collection in self._rank_ready:
            return self._rank_ready[collection]
        active = PROJECT_ACTIVE if collection == PROJECTS else True
        hit = await self.gw.find_one(collection, {"is_active": active, "display_rank": {"$gt": 0}}, {"_id": 1})
        self._rank_ready[collection] = hit is not None
        return self._rank_ready[collection]

    async def list_properties(self, category: str, q: ListQuery) -> tuple[list[dict], int, str]:
        """(cards, total, rank_source) where rank_source is 'stored' or 'computed-fallback'."""
        skip = (q.page - 1) * q.limit
        if await self._has_rank(PROPERTIES, {}):
            flt = property_filter(category, q, self.s)
            docs, total = await _both(
                self.gw.find(PROPERTIES, flt, PROPERTY_CARD_PROJECTION, sort=property_sort(category, q), skip=skip, limit=q.limit),
                self.gw.count(PROPERTIES, flt),
            )
            cards = [mapping.property_card(r) for d in docs if (r := mapping.property_row(d, require_publishable=False))]
            return cards, total, "stored"
        if not self.s.rank_fallback:
            raise ApiError(503, "RANK_NOT_READY", "display_rank has not been backfilled yet")
        return await self._fallback_properties_full(category, q)

    async def list_projects(self, kind: str, q: ListQuery) -> tuple[list[dict], int, str]:
        skip = (q.page - 1) * q.limit
        if await self._has_rank(PROJECTS, {}):
            flt = project_filter(kind, q, self.s)
            sort = RANK_SORT if q.sort == "rank" else [("scraped_at", -1), ("_id", 1)]
            docs, total = await _both(
                self.gw.find(PROJECTS, flt, PROJECT_CARD_PROJECTION, sort=sort, skip=skip, limit=q.limit),
                self.gw.count(PROJECTS, flt),
            )
            cards = [mapping.project_card(r) for d in docs if (r := mapping.project_row(d, require_publishable=False))]
            return cards, total, "stored"
        if not self.s.rank_fallback:
            raise ApiError(503, "RANK_NOT_READY", "display_rank has not been backfilled yet")
        return await self._fallback_projects(kind, q, skip)

    # ------------------------------------------------------------------ freshness
    async def freshness(self) -> dict[str, dict[str, str | None]]:
        """Newest scraped_at among the served rows of each category/kind: the site's sitemap <lastmod>
        (it used to read the feed manifest's generatedAt). One indexed find(limit 1) per segment."""
        out: dict[str, dict[str, str | None]] = {"properties": {}, "projects": {}}

        async def newest(coll: str, flt: dict, sort: list) -> str | None:
            docs = await self.gw.find(coll, flt, {"scraped_at": 1}, sort=sort, limit=1)
            d = mapping.decode_bson(docs[0]) if docs else {}
            ts = d.get("scraped_at")
            return ts.isoformat() if isinstance(ts, datetime) else None

        from app.params import CATEGORY_SLUGS, KIND_SLUGS

        for cat in CATEGORY_SLUGS:
            out["properties"][cat] = await newest(PROPERTIES, property_filter(cat, ListQuery(), self.s), [("scraped_at", -1), ("_id", 1)])
        for kind in KIND_SLUGS:
            out["projects"][kind] = await newest(PROJECTS, project_filter(kind, ListQuery(), self.s), [("scraped_at", -1), ("_id", 1)])
        return out

    # ------------------------------------------------------------------ export (full rows, paged)
    async def _export(self, coll: str, base: dict, projection: dict, to_row: Any, page: int, limit: int) -> tuple[list[dict], int]:
        """Rows with a `feed_pos` snapshot first, by position (identical to data/feed/<segment>.json at
        backfill time); rows scraped later follow, by _id. Both parts use the ix_api_*feedpos index."""
        if not await self._has_rank(coll, {}):
            raise ApiError(503, "RANK_NOT_READY", "display_rank has not been backfilled yet")
        snap, rest = {**base, "feed_pos": {"$gte": 0}}, {**base, "feed_pos": None}
        order = [("feed_pos", 1), ("_id", 1)]
        n_snap, n_rest = await _both(self.gw.count(coll, snap), self.gw.count(coll, rest))
        skip = (page - 1) * limit
        docs: list[dict] = []
        if skip < n_snap:
            docs = await self.gw.find(coll, snap, projection, sort=order, skip=skip, limit=limit)
        if len(docs) < limit and n_rest:
            docs += await self.gw.find(coll, rest, projection, sort=order, skip=max(0, skip - n_snap), limit=limit - len(docs))
        return [r for d in docs if (r := to_row(d))], n_snap + n_rest

    async def export_properties(self, category: str, page: int, limit: int) -> tuple[list[dict], int]:
        """Full feed rows (the detail shape) in FEED order, so the site can rebuild the segment it reads today.
        Order matters to the site: some pages take "the first N matching rows" of the raw segment."""
        base = property_filter(category, ListQuery(), self.s)
        return await self._export(PROPERTIES, base, mapping.PROPERTY_PROJECTION, mapping.property_row, page, limit)

    async def export_projects(self, kind: str, page: int, limit: int) -> tuple[list[dict], int]:
        base = project_filter(kind, ListQuery(), self.s)
        return await self._export(PROJECTS, base, mapping.PROJECT_PROJECTION, mapping.project_row, page, limit)

    # ---- computed fallback (tests / pre-backfill only; bounded, flagged via header) ----
    async def _fallback_properties_full(self, category: str, q: ListQuery) -> tuple[list[dict], int, str]:
        flt = property_filter(category, q, self.s, ranked=False)
        docs = await self.gw.find(
            PROPERTIES, flt, mapping.PROPERTY_PROJECTION, sort=[("_id", 1)], limit=self.s.rank_fallback_cap
        )
        scored: list[tuple[int, str, dict]] = []
        for d in docs:
            row = mapping.property_row(d)
            if row is None:
                continue
            scored.append((rank_for_listing_row(row, mapping._first_seen(mapping.decode_bson(d)), d.get("feed_pos"), category == "commercial"), d["_id"], row))
        key = {
            "rank": lambda t: (-t[0], t[1]),
            "price_asc": lambda t: (_pv(t[2], category), t[1]),
            "price_desc": lambda t: (-_pv(t[2], category), t[1]),
            "newest": lambda t: (t[2].get("updatedAt") or "", t[1]),
        }[q.sort]
        scored.sort(key=key, reverse=(q.sort == "newest"))
        skip = (q.page - 1) * q.limit
        window = scored[skip: skip + q.limit]
        return [mapping.property_card(r) for _, _, r in window], len(scored), "computed-fallback"

    async def _fallback_projects(self, kind: str, q: ListQuery, skip: int) -> tuple[list[dict], int, str]:
        flt = project_filter(kind, q, self.s, ranked=False)
        docs = await self.gw.find(PROJECTS, flt, mapping.PROJECT_PROJECTION, sort=[("_id", 1)], limit=self.s.rank_fallback_cap)
        scored = []
        for d in docs:
            rec = mapping.project_record(d)
            if rec is None or mapping.project_kind(rec) != kind:
                continue
            row = mapping.project_row(d)
            if row is None:
                continue
            scored.append((rank_for_project_row(row, mapping._first_seen(mapping.decode_bson(d))), d["_id"], row))
        scored.sort(key=lambda t: (-t[0], t[1]))
        window = scored[skip: skip + q.limit]
        return [mapping.project_card(r) for _, _, r in window], len(scored), "computed-fallback"

    # ------------------------------------------------------------------ aggregates
    async def facets(self, category: str, city: str | None) -> dict[str, Any]:
        base = {
            "is_active": True,
            "city": {"$in": _cities(self.s, city)},
            "listing_type": {"$in": listing_types_for(category)},
            "canonical_id": None,
        }
        groups = await self.gw.aggregate(
            PROPERTIES,
            [{"$match": base}, {"$group": {"_id": {"t": "$property_type", "b": "$bedrooms"}, "n": {"$sum": 1}}}],
        )
        rk_groups = await self.gw.aggregate(
            PROPERTIES,
            [{"$match": {**base, "bedrooms": {"$gt": 0}, "configuration": {"$regex": r"\brk\b", "$options": "i"}}},
             {"$group": {"_id": "$bedrooms"}}],
        )
        type_counts: dict[str, int] = {}
        beds: set[int] = set()
        for g in groups:
            t, b, n = g["_id"].get("t"), g["_id"].get("b"), g["n"]
            if t:
                type_counts[t] = type_counts.get(t, 0) + n
            if isinstance(b, (int, float)) and b > 0:
                beds.add(int(b))
        labels = _PROPERTY_TYPE_LABELS
        return {
            "propertyTypes": sorted(
                ({"value": v, "label": labels.get(v, v), "count": c} for v, c in type_counts.items()),
                key=lambda o: (-o["count"], o["value"]),
            ),
            "bedrooms": sorted(beds),
            "rk": sorted(int(g["_id"]) for g in rk_groups if isinstance(g["_id"], (int, float))),
        }

    async def sector_stats(self, category: str, city: str | None) -> list[dict[str, Any]]:
        price_field = "$rent_monthly" if category == "rent" else "$price"
        match = {
            "is_active": True, "canonical_id": None,
            "city": {"$in": _cities(self.s, city)},
            "listing_type": {"$in": listing_types_for(category)},
            "sector": {"$ne": None},
            ("rent_monthly" if category == "rent" else "price"): {"$gt": 0},
        }
        if self.s.median_native:
            group: dict[str, Any] = {
                "_id": "$sector", "count": {"$sum": 1},
                "medianPrice": {"$median": {"input": price_field, "method": "approximate"}},
                "medianPricePerSqft": {"$median": {"input": "$price_per_sqft", "method": "approximate"}},
            }
            rows = await self.gw.aggregate(PROPERTIES, [{"$match": match}, {"$group": group}, {"$sort": {"count": -1, "_id": 1}}])
            return [
                {"sector": r["_id"], "count": r["count"], "medianPrice": _f(r.get("medianPrice")),
                 "medianPricePerSqft": _f(r.get("medianPricePerSqft"))}
                for r in rows
            ]
        # portable path (no $median): small, bounded, used by offline tests only
        rows = await self.gw.aggregate(
            PROPERTIES,
            [{"$match": match}, {"$group": {"_id": "$sector", "prices": {"$push": price_field}, "ppsf": {"$push": "$price_per_sqft"}}}],
        )
        out = []
        for r in rows:
            prices = sorted(_f(p) for p in r["prices"] if p is not None)
            ppsf = sorted(_f(p) for p in r["ppsf"] if p is not None)
            out.append({"sector": r["_id"], "count": len(prices), "medianPrice": _median(prices), "medianPricePerSqft": _median(ppsf)})
        return sorted(out, key=lambda o: (-o["count"], o["sector"]))

    async def sitemap(self, kind: str, page: int) -> tuple[list[dict], int]:
        size = self.s.sitemap_page_size
        skip = (page - 1) * size
        if kind.startswith("project-"):
            flt = {"is_active": PROJECT_ACTIVE, "city": {"$in": list(self.s.published_cities)}, "display_rank": {"$gt": 0},
                   "feed_kind": kind.split("-", 1)[1]}
            coll, proj = PROJECTS, {"name": 1, "scraped_at": 1, "last_seen_at": 1}
        else:
            flt = {"is_active": True, "city": {"$in": list(self.s.published_cities)}, "display_rank": {"$gt": 0},
                   "listing_type": {"$in": listing_types_for(kind)}}
            coll, proj = PROPERTIES, {"title": 1, "project_name": 1, "scraped_at": 1, "last_seen_at": 1}
        docs, total = await _both(self.gw.find(coll, flt, proj, sort=RANK_SORT, skip=skip, limit=size), self.gw.count(coll, flt))
        items = []
        for d in docs:
            d = mapping.decode_bson(d)
            dates = [x for x in (d.get("scraped_at"), d.get("last_seen_at")) if isinstance(x, datetime)]
            items.append({
                "id": d["_id"],
                "title": d.get("title") or d.get("project_name") or d.get("name") or "",
                "updatedAt": max(dates).isoformat() if dates else None,
            })
        return items, total


# ----------------------------------------------------------------------------- helpers
import asyncio  # noqa: E402


async def _both(a: Any, b: Any) -> tuple[Any, Any]:
    return await asyncio.gather(a, b)


def _cat_name(slug: str) -> str:
    from app.params import CATEGORY_SLUGS

    return CATEGORY_SLUGS[slug]


def _f(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v.to_decimal()) if hasattr(v, "to_decimal") else float(v)
    except (TypeError, ValueError):
        return None


def _median(xs: list[float]) -> float | None:
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _pv(row: dict, category: str) -> float:
    v = row.get("rentMonthly") if category == "rent" else row.get("priceValue")
    return float(v) if v is not None else float("inf")


_PROPERTY_TYPE_LABELS = {
    "apartment": "Apartment", "builder_floor": "Builder Floor", "independent_house": "Independent House",
    "villa": "Villa", "plot": "Plot", "penthouse": "Penthouse", "studio": "Studio", "office": "Office",
    "retail_shop": "Retail Shop", "showroom": "Showroom", "warehouse": "Warehouse",
    "co_working": "Co-working Space", "farmhouse": "Farmhouse", "serviced_apartment": "Serviced Apartment",
    "other": "Other",
}
