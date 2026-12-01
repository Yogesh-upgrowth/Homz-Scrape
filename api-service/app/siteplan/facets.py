"""Port of lib/listings/facets.ts, filters and gating only (no labels or descriptions: the site
keeps those; aggregates store slugs and counts and the site resolves the rest with its own
resolveLocationHub).
"""

from __future__ import annotations

import re
from typing import Any

from .filters import Ctx, filter_properties
from .location import (
    GURGAON_CORRIDORS,
    GURGAON_LOCALITIES,
    corridor_by_slug,
    locality_by_slug,
)

LISTING_PAGE_SIZE = 24
MIN_HUB_LISTINGS = 8
MIN_LOCALITY_FLOOR_LISTINGS = 3
SITEMAP_MAX_PAGE = 2  # lib/seo/sitemapSegments.ts (the parity oracle reads the site's value)
SECTOR_BHK_BEDROOMS = ("1", "2", "3", "4")

PRIORITY_SECTOR_TOKENS = frozenset(
    ["56", "57", "65", "67", "70", "79", "82", "84", "85", "89", "102", "106", "109", "111", "113"]
)


def is_priority_sector(token: Any) -> bool:
    return bool(token and str(token).lower() in PRIORITY_SECTOR_TOKENS)


def _f(slug: str, **filters: Any) -> dict:
    return {"slug": slug, "filters": filters}


BUY_FACETS = [
    _f("1-bhk", bedrooms="1"),
    _f("2-bhk", bedrooms="2"),
    _f("3-bhk", bedrooms="3"),
    _f("4-bhk", bedrooms="4"),
    _f("under-1-crore", budget="under-1cr"),
    _f("under-2-crore", budget="under-2cr"),
    _f("ready-to-move", possession="ready-to-move"),
    _f("plots", propertyType="plot"),
    _f("builder-floors", propertyType="builder_floor"),
    _f("villas", propertyType="villa"),
    _f("luxury-apartments", propertyType="apartment", budget="above-5cr"),
]
RENT_FACETS = [
    _f("1-bhk", bedrooms="1"),
    _f("2-bhk", bedrooms="2"),
    _f("3-bhk", bedrooms="3"),
    _f("4-bhk", bedrooms="4"),
    _f("under-15000", budget="under-15k"),
    _f("under-25000", budget="under-25k"),
    _f("25000-to-50000", budget="25k-50k"),
    _f("50000-to-100000", budget="50k-1l"),
    _f("luxury-rentals", budget="1l-3l"),
    _f("independent-house", propertyType="independent_house"),
    _f("villas", propertyType="villa"),
    _f("furnished-flats", furnishing="Furnished"),
    _f("semi-furnished-flats", furnishing="Semi-furnished"),
    _f("studio-apartments", propertyType="studio"),
]


def static_facets_for(category: str) -> list[dict]:
    if category == "Sale":
        return BUY_FACETS
    if category == "Rent":
        return RENT_FACETS
    return []


_SECTOR_SLUG_RE = re.compile(r"^sector-([0-9]{1,3})([a-d])?\Z")
_LOCALITY_FLOOR_RE = re.compile(r"^builder-floors-in-([a-z0-9-]+)\Z")
_SECTOR_BHK_RE = re.compile(r"^([1-4])-bhk-in-sector-([0-9]{1,3})([a-d])?\Z")


def locality_floor_hub_slug(locality_slug: str) -> str:
    return f"builder-floors-in-{locality_slug}"


def sector_hub_slug(token: str) -> str:
    return f"sector-{token}"


def sector_bhk_hub_slug(bhk: str, token: str) -> str:
    return f"{bhk}-bhk-in-{sector_hub_slug(token)}"


def resolve_location_hub(category: str, slug: str) -> dict | None:
    """The hub's slug, filters and location (what the gates and counts need)."""
    m = _SECTOR_BHK_RE.match(slug)
    if m and category in ("Sale", "Rent"):
        bhk = m.group(1)
        token = f"{int(m.group(2))}{(m.group(3) or '').lower()}"
        if sector_bhk_hub_slug(bhk, token) != slug:
            return None
        return {"slug": slug, "filters": {"sector": token, "bedrooms": bhk}, "location": {"kind": "sector", "token": token}, "bhk": bhk}
    m = _SECTOR_SLUG_RE.match(slug)
    if m:
        token = f"{int(m.group(1))}{(m.group(2) or '').lower()}"
        if sector_hub_slug(token) != slug:
            return None
        return {"slug": slug, "filters": {"sector": token}, "location": {"kind": "sector", "token": token}}
    floors = _LOCALITY_FLOOR_RE.match(slug)
    locality = locality_by_slug(floors.group(1) if floors else slug)
    if locality and category in ("Sale", "Rent"):
        if floors:
            return {
                "slug": slug,
                "filters": {"locality": locality.slug, "propertyType": "builder_floor"},
                "location": {"kind": "locality", "slug": locality.slug},
                "propertyType": "builder_floor",
            }
        return {"slug": slug, "filters": {"locality": locality.slug}, "location": {"kind": "locality", "slug": locality.slug}}
    corridor = corridor_by_slug(slug)
    if corridor:
        return {"slug": slug, "filters": {"corridor": corridor.slug}, "location": {"kind": "corridor", "slug": corridor.slug}}
    return None


def resolve_facet(category: str, slug: str) -> dict | None:
    for f in static_facets_for(category):
        if f["slug"] == slug:
            return f
    return resolve_location_hub(category, slug)


def _hub_sort(hubs: list[dict]) -> list[dict]:
    # b.count - a.count || a.slug.localeCompare(b.slug); slugs are [a-z0-9-] so ICU order == code point order
    return sorted(hubs, key=lambda h: (-h["count"], h["facet"]["slug"]))


def build_location_hubs(properties: list[dict], category: str, ctx: Ctx) -> list[dict]:
    sector_counts: dict[str, int] = {}
    corridor_counts: dict[str, int] = {}
    locality_counts: dict[str, int] = {}
    for p in properties:
        t = ctx.sector(p)
        if t:
            sector_counts[t] = sector_counts.get(t, 0) + 1
        c = ctx.corridor(p)
        if c:
            corridor_counts[c] = corridor_counts.get(c, 0) + 1
        l = ctx.locality(p)
        if l:
            locality_counts[l] = locality_counts.get(l, 0) + 1
    hubs: list[dict] = []
    for token, count in sector_counts.items():
        if count < MIN_HUB_LISTINGS:
            continue
        facet = resolve_location_hub(category, sector_hub_slug(token))
        if facet:
            hubs.append({"facet": facet, "count": count})
    for c in GURGAON_CORRIDORS:
        count = corridor_counts.get(c.slug, 0)
        if count < MIN_HUB_LISTINGS:
            continue
        facet = resolve_location_hub(category, c.slug)
        if facet:
            hubs.append({"facet": facet, "count": count})
    for l in GURGAON_LOCALITIES:
        count = locality_counts.get(l.slug, 0)
        if count < MIN_HUB_LISTINGS:
            continue
        facet = resolve_location_hub(category, l.slug)
        if facet:
            hubs.append({"facet": facet, "count": count})
    return _hub_sort(hubs)


def build_sector_bhk_hubs(properties: list[dict], category: str, ctx: Ctx) -> list[dict]:
    from .filters import is_num
    from .location import js_string

    if category not in ("Sale", "Rent"):
        return []
    rough: dict[str, int] = {}
    for p in properties:
        token = ctx.sector(p)
        if not token or not is_num(p.get("bedrooms")):
            continue
        key = f"{js_string(p['bedrooms'])}|{token}"
        rough[key] = rough.get(key, 0) + 1
    hubs: list[dict] = []
    for key, n in rough.items():
        if n < MIN_HUB_LISTINGS:
            continue
        bhk, token = key.split("|")
        if bhk not in SECTOR_BHK_BEDROOMS:
            continue
        facet = resolve_location_hub(category, sector_bhk_hub_slug(bhk, token))
        if not facet:
            continue
        count = len(filter_properties(properties, facet["filters"], category, ctx))
        if count >= MIN_HUB_LISTINGS:
            hubs.append({"facet": facet, "count": count})
    return _hub_sort(hubs)


def build_locality_floor_hubs(properties: list[dict], category: str, ctx: Ctx) -> list[dict]:
    if category not in ("Sale", "Rent"):
        return []
    hubs: list[dict] = []
    for l in GURGAON_LOCALITIES:
        facet = resolve_location_hub(category, locality_floor_hub_slug(l.slug))
        if not facet:
            continue
        count = len(filter_properties(properties, facet["filters"], category, ctx))
        if count >= MIN_LOCALITY_FLOOR_LISTINGS:
            hubs.append({"facet": facet, "count": count})
    return hubs
