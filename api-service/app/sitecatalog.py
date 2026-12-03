"""Reads of the precomputed `site` fields (Option A): everything the site's whole-segment logic decides is
stored on each properties document by scripts/backfill_site_plan.py (the `site` subdocument) and in the small
`site_aggregates` collection by scripts/backfill_site_aggregates.py, so a page needs ONE record or ONE page of
rows and never a whole segment. Nothing here computes anything; it only looks things up by indexed field.

Stored `site` subdocument (contract, see README "Site plan fields"):
  hidden            true for withheld listings (no other field)
  pos               0-based position in the served segment order (= feed order; HIDDEN dropped)
  spos              0-based position in the site's sorted order (RERA/photo order, what pagination shows)
  slug, tail        slugForProperty(sanitised row), last 8 chars of the id tail
  sector, society   listingSectorToken, textKey(extractProjectName)
  indexable, reasons, canonical_slug, posting_ids, project_record, price_ctx, similar, in_sitemap, ...
A document that is not served has no `site` field.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from app import mapping
from app.catalog import _both, _cat_name
from app.config import Settings
from app.db import PROPERTIES, Gateway
from app.errors import ApiError
from app.params import listing_types_for
from app.siteplan import filterkeys as FK

AGGREGATES = "site_aggregates"
SITE_PROJECTS = "site_projects"
CITY_RE = re.compile(r"^[A-Za-z]{2,12}$")
MATCH_RE = re.compile(r"^[a-z0-9\-]{1,240}$")  # slugify() output: [a-z0-9-], may start with a dash
SECTOR_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{0,59}$")
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~\-]{0,239}$")
# Listing slugs come from titles, so some start with "-" (a title that began with a minus sign, e.g. ".../-10-bhk-villa-...").
# Allowed for listings only; it still needs at least one letter or digit, and is only ever an equality match in Mongo.
LISTING_SLUG_RE = re.compile(r"^(?=.*[A-Za-z0-9])[A-Za-z0-9._~\-]{1,240}$")
TAIL_RE = re.compile(r"^[A-Za-z0-9]{4,16}$")
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9 \-]{0,119}$")
AGG_ID_RE = re.compile(r"^[a-z0-9][a-z0-9:_.\-]{0,119}$")
MAX_IDS = 30

PROPERTY_SITE_PROJECTION: dict[str, int] = {**mapping.PROPERTY_PROJECTION, "site": 1}
# What a card page needs next to each row (the card href inputs) and nothing else.
PAGE_SITE_KEYS = ("slug", "canonical_slug", "project_record", "indexable", "reasons", "pos", "spos")


def _site_view(doc: dict[str, Any], keys: tuple[str, ...] | None = None) -> dict[str, Any]:
    site = doc.get("site") or {}
    if keys is None:
        return site
    return {k: site.get(k) for k in keys if k in site}


class SiteCatalog:
    def __init__(self, gw: Gateway, settings: Settings):
        self.gw = gw
        self.s = settings

    def _base(self, category: str) -> dict[str, Any]:
        return {
            "is_active": True,
            "city": {"$in": list(self.s.published_cities)},
            "listing_type": {"$in": listing_types_for(category)},
        }

    def _entries(self, docs: list[dict], keys: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        out = []
        for d in docs:
            row = mapping.property_row(d, require_publishable=False)
            if row is not None:
                out.append({"row": row, "site": _site_view(d, keys)})
        return out

    # ---------------------------------------------------------------- lookups
    async def by_slug(self, category: str, slug: str) -> dict[str, Any]:
        """The record the site resolves for a unit URL today: the FIRST row (segment order) whose slug matches."""
        if not LISTING_SLUG_RE.match(slug):
            raise ApiError(404, "NOT_FOUND", "Property not found")
        flt = {**self._base(category), "site.slug": slug, "site.pos": {"$gte": 0}}  # hidden rows have no pos: 404 like the site
        docs = await self.gw.find(PROPERTIES, flt, PROPERTY_SITE_PROJECTION, sort=[("site.pos", 1)], limit=1)
        entries = self._entries(docs)
        if not entries or mapping.property_category(docs[0]) != _cat_name(category):
            raise ApiError(404, "NOT_FOUND", "Property not found")
        return entries[0]

    async def by_ids(self, category: str, ids: list[str]) -> list[dict[str, Any]]:
        """Rows (with `site`) of up to 30 ids, in segment order. Unknown or hidden ids are left out."""
        flt = {**self._base(category), "_id": {"$in": ids}, "site.pos": {"$gte": 0}}
        docs = await self.gw.find(PROPERTIES, flt, PROPERTY_SITE_PROJECTION, sort=[("site.pos", 1)], limit=len(ids))
        return self._entries(docs)

    async def by_tail(self, category: str, tail: str) -> list[dict[str, Any]]:
        """{id, slug} of every listing sharing an 8-char id tail (the site's moved-slug redirect)."""
        if not TAIL_RE.match(tail):
            return []
        flt = {**self._base(category), "site.tail": tail, "site.pos": {"$gte": 0}}
        docs = await self.gw.find(PROPERTIES, flt, {"site.slug": 1}, sort=[("site.pos", 1)], limit=500)
        return [{"id": d["_id"], "slug": (d.get("site") or {}).get("slug")} for d in docs]

    # ---------------------------------------------------------------- pages
    async def site_page(self, category: str, page: int, limit: int) -> tuple[list[dict[str, Any]], int]:
        """Rows of the site's sorted segment [ (page-1)*limit, page*limit ): unfiltered pagination."""
        start = (page - 1) * limit
        flt = {**self._base(category), "site.spos": {"$gte": start, "$lt": start + limit}}
        total_flt = {**self._base(category), "site.spos": {"$gte": 0}}
        docs, total = await _both(
            self.gw.find(PROPERTIES, flt, PROPERTY_SITE_PROJECTION, sort=[("site.spos", 1)], limit=limit),
            self.gw.count(PROPERTIES, total_flt),
        )
        return self._entries(docs, PAGE_SITE_KEYS), total

    async def slice(
        self, category: str, *, sector: str | None, society: str | None, page: int, limit: int, order: str,
        society_slug: str | None = None, corridor: str | None = None, locality: str | None = None
    ) -> tuple[list[dict[str, Any]], int]:
        """A bounded slice: the rows of one sector token and/or one society key, in segment (`pos`) or
        sorted (`spos`) order. For the sector hubs and society comparisons; never a whole segment."""
        if not (sector or society or society_slug or corridor or locality):
            raise ApiError(400, "INVALID_PARAMETER", "sector, society, society_slug, corridor or locality is required")
        flt = {**self._base(category)}
        if sector:
            flt["site.sector"] = sector
        if society:
            flt["site.society"] = society
        if society_slug:  # slugify(extractProjectName): the key the site files a listing under a project (listingsByProject)
            flt["site.society_slug"] = society_slug
        if corridor:
            flt["site.corridor"] = corridor
        if locality:
            flt["site.locality"] = locality
        key = "site.spos" if order == "spos" else "site.pos"
        docs, total = await _both(
            self.gw.find(PROPERTIES, flt, PROPERTY_SITE_PROJECTION, sort=[(key, 1)], skip=(page - 1) * limit, limit=limit),
            self.gw.count(PROPERTIES, flt),
        )
        return self._entries(docs, PAGE_SITE_KEYS), total

    async def filtered(self, category: str, params: dict[str, str], page: int, limit: int) -> tuple[list[dict[str, Any]], int]:
        """Rows of the site's sorted segment that filterProperties(sorted, params, category) keeps, in sorted order
        (`site.spos`), one page. `params` is FK.normalise() output, already validated (FK.valid)."""
        cond = FK.mongo_filter(_cat_name(category), params)
        if cond is None:
            return [], 0
        flt = {**self._base(category), "site.spos": {"$gte": 0}, **cond}
        docs, total = await _both(
            self.gw.find(PROPERTIES, flt, PROPERTY_SITE_PROJECTION, sort=[("site.spos", 1)], skip=(page - 1) * limit, limit=limit),
            self.gw.count(PROPERTIES, flt),
        )
        return self._entries(docs, PAGE_SITE_KEYS), total

    # ---------------------------------------------------------------- aggregates, sitemap
    async def aggregate(self, agg_id: str) -> dict[str, Any]:
        if not AGG_ID_RE.match(agg_id):
            raise ApiError(404, "NOT_FOUND", "Aggregate not found")
        doc = await self.gw.find_one(AGGREGATES, {"_id": agg_id}, {})
        if doc is None:
            raise ApiError(404, "NOT_FOUND", "Aggregate not found")
        doc = mapping.decode_bson(doc)
        doc.pop("_id", None)
        return doc

    async def sitemap_units(self, category: str, page: int) -> tuple[list[dict[str, Any]], int]:
        """Unit pages the site's sitemap lists (site.in_sitemap), in segment order: slug + lastmod."""
        size = self.s.sitemap_page_size
        flt = {**self._base(category), "site.in_sitemap": True}
        docs, total = await _both(
            self.gw.find(
                PROPERTIES, flt, {"site.slug": 1, "scraped_at": 1, "last_seen_at": 1},
                sort=[("site.pos", 1)], skip=(page - 1) * size, limit=size,
            ),
            self.gw.count(PROPERTIES, flt),
        )
        items = []
        for d in docs:
            d = mapping.decode_bson(d)
            dates = [x for x in (d.get("scraped_at"), d.get("last_seen_at")) if isinstance(x, datetime)]
            items.append({"slug": (d.get("site") or {}).get("slug"), "updatedAt": max(dates).isoformat() if dates else None})
        return items, total

    # ---------------------------------------------------------------- project catalogue (stored output of the site's own code)
    # Collection `site_projects`, written by scripts/backfill_site_catalogue.py from the site's
    # scripts/build-derived-aggregates.mjs: one document per catalogue project
    #   {_id: "<city>:<slug>", city, slug, ord (catalogue order), sector_slug, json (the NormalizedProject as JSON text)}
    # and one per collapsed duplicate {_id: "<city>:<alias>", city, slug, alias_of}. JSON text keeps the exact
    # value the site's normaliser produced (no BSON key or number-type surprises).
    @staticmethod
    def _project(doc: dict[str, Any]) -> dict[str, Any]:
        return json.loads(doc["json"])

    def _check_city(self, city: str) -> None:
        if not CITY_RE.match(city):
            raise ApiError(404, "NOT_FOUND", "Project not found")

    async def project_by_slug(self, city: str, slug: str) -> dict[str, Any]:
        """getProjectBySlugResolved(): the project, plus the slug whose page is canonical (a collapsed duplicate
        resolves to its survivor)."""
        self._check_city(city)
        if not SLUG_RE.match(slug):
            raise ApiError(404, "NOT_FOUND", "Project not found")
        doc = await self.gw.find_one(SITE_PROJECTS, {"_id": f"{city}:{slug}"}, {})
        if doc is not None and doc.get("alias_of"):
            doc = await self.gw.find_one(SITE_PROJECTS, {"_id": f"{city}:{doc['alias_of']}"}, {})
        if doc is None or "json" not in doc:
            raise ApiError(404, "NOT_FOUND", "Project not found")
        return {"project": self._project(doc), "canonicalSlug": doc["slug"]}

    async def project_match(self, city: str, wanted: str) -> dict[str, Any] | None:
        """matchProject(): exact slug, else the FIRST project (catalogue order) whose slug starts with `wanted` or
        is a prefix of it. None when there is no hit (the site then shows no project block)."""
        self._check_city(city)
        if not MATCH_RE.match(wanted):
            return None
        exact = await self.gw.find_one(SITE_PROJECTS, {"_id": f"{city}:{wanted}", "ord": {"$gte": 0}}, {})
        if exact is not None:
            return self._project(exact)
        prefixes = [wanted[:i] for i in range(1, len(wanted))]
        flt = {"city": city, "ord": {"$gte": 0}, "$or": [{"slug": {"$in": prefixes}}, {"slug": {"$regex": "^" + re.escape(wanted)}}]}
        docs = await self.gw.find(SITE_PROJECTS, flt, {}, limit=50)
        if not docs:
            return None
        return self._project(min(docs, key=lambda d: d["ord"]))

    async def projects_page(self, city: str, page: int, limit: int, sector_slug: str | None = None) -> tuple[list[dict[str, Any]], int]:
        """The catalogue in catalogue order (the order every site list shows), optionally one sector."""
        self._check_city(city)
        flt: dict[str, Any] = {"city": city, "ord": {"$gte": 0}}
        if sector_slug:
            if not SECTOR_SLUG_RE.match(sector_slug):
                return [], 0
            flt["sector_slug"] = sector_slug
        docs, total = await _both(
            self.gw.find(SITE_PROJECTS, flt, {}, sort=[("ord", 1)], skip=(page - 1) * limit, limit=limit),
            self.gw.count(SITE_PROJECTS, flt),
        )
        return [self._project(d) for d in docs], total

    # ---------------------------------------------------------------- readiness (operator check, never cached)
    REQUIRED_AGGREGATES = (
        "facets", "meta", "sector_counts", "location_hubs", "city_cuts", "city_market", "sitemap", "other_area_units", "society_markets",
    )

    async def readiness(self) -> dict[str, Any]:
        """Is the derived data complete? A site in api mode against an API that is not READY answers 404 for every unit
        page (a unit with no `site.slug` does not exist) and the site caches those 404s, so check this before the flip.
        `ready` is true when every active listing has its plan and filter keys, and every aggregate and the stored
        catalogue exist."""
        out: dict[str, Any] = {"properties": {}, "problems": []}
        for slug in ("sale", "rent", "commercial", "pg"):
            # Only SERVED listings carry a plan (backfill_site_plan covers display_rank > 0: duplicates and unpublishable
            # rows have display_rank 0 and are never listed), so count that set, not every active row.
            base = {**self._base(slug), "display_rank": {"$gt": 0}}
            served = await self.gw.count(PROPERTIES, base)
            planned = await self.gw.count(PROPERTIES, {**base, "site.spos": {"$gte": 0}})
            hidden = await self.gw.count(PROPERTIES, {**base, "site.hidden": True})
            filt = await self.gw.count(PROPERTIES, {**base, "site.f": {"$exists": True}})
            out["properties"][slug] = {"active": served, "with_plan": planned, "hidden": hidden, "with_filter_keys": filt}
            if served and planned + hidden < served:
                out["problems"].append(f"{slug}: {served - planned - hidden} active listings have no site plan (run backfill_site_plan.py)")
            if planned and filt < planned:
                out["problems"].append(f"{slug}: {planned - filt} planned listings have no filter keys (run backfill_site_plan.py)")
        have = {d["_id"] for d in await self.gw.find(AGGREGATES, {}, {"_id": 1}, limit=500)}
        need = [f"properties:{c}:{n}" for c in ("sale", "rent") for n in self.REQUIRED_AGGREGATES] + ["properties:sale:sector_psf", "projects:ggn:sectors"]
        missing = [a for a in need if a not in have]
        if missing:
            out["problems"].append("missing aggregates: " + ", ".join(missing[:12]) + (" ..." if len(missing) > 12 else ""))
        catalogue = await self.gw.count(SITE_PROJECTS, {"city": "ggn", "ord": {"$gte": 0}})
        out["catalogue_projects"] = catalogue
        if catalogue == 0:
            out["problems"].append("stored project catalogue is empty (run build-derived-aggregates.mjs + backfill_site_catalogue.py)")
        out["ready"] = not out["problems"]
        return out
