"""Port of the parts of lib/listings/filters.ts the aggregates need: the three stable sorts that
build the site's `sorted` segment, filterProperties and computeFacets.

`filter_properties` takes a `Ctx` that memoises the per-row location tokens (the sitemap applies
hundreds of facet filters to the same 25k rows) and supplies the unitFacts() furnishing.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from app import rank as R
from .location import (
    js_string,
    listing_corridor_slug,
    listing_locality_slug,
    listing_sector_token,
)

COMING_SOON_IMAGE_HASH = R.COMING_SOON_IMAGE_HASH

PROPERTY_TYPE_LABELS = {
    "apartment": "Apartment",
    "builder_floor": "Builder Floor",
    "independent_house": "Independent House",
    "villa": "Villa",
    "plot": "Plot",
    "penthouse": "Penthouse",
    "studio": "Studio",
    "office": "Office",
    "retail_shop": "Retail Shop",
    "showroom": "Showroom",
    "warehouse": "Warehouse",
    "co_working": "Co-working Space",
    "farmhouse": "Farmhouse",
    "serviced_apartment": "Serviced Apartment",
    "other": "Other",
}

BUDGET_RANGES_SALE = {
    "under-50l": (0, 5_000_000),
    "50l-1cr": (5_000_000, 10_000_000),
    "1cr-2cr": (10_000_000, 20_000_000),
    "above-2cr": (20_000_000, None),
    "under-1cr": (0, 10_000_000),
    "under-2cr": (0, 20_000_000),
    "above-5cr": (50_000_000, None),
}
BUDGET_RANGES_RENT = {
    "under-15k": (0, 15_000),
    "under-25k": (0, 25_000),
    "25k-50k": (25_000, 50_000),
    "50k-1l": (50_000, 100_000),
    "1l-3l": (100_000, 300_000),
    "above-3l": (300_000, None),
}
INVESTMENT_GRADE_THRESHOLD = 60

_RK_RE = re.compile(r"\brk\b", re.I | re.A)
_INT_PREFIX = re.compile(r"\s*[+-]?\d+")


def is_num(v: Any) -> bool:
    """JS `typeof v === "number"` for a JSON value (NaN cannot occur in JSON)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_rk_configuration(configuration: Any) -> bool:
    return bool(_RK_RE.search(configuration or ""))


def is_rent_scale(category: str) -> bool:
    return category in ("Rent", "Pg")


# ---- the sorts (stable, like Array.prototype.sort) -------------------------------------------

def sort_by_image_first(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda p: 0 if R.has_valid_image(p.get("images")) else 1)


def sort_by_rera_first(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda p: 0 if R.has_rera(p) else 1)


def sort_demoted_last(rows: list[dict]) -> list[dict]:
    tiers: list[list[dict]] = [[], [], []]
    for p in rows:
        tiers[R.demotion_tier(p)].append(p)
    return tiers[0] + tiers[1] + tiers[2]


def sorted_segment(rows: list[dict]) -> list[dict]:
    return sort_demoted_last(sort_by_rera_first(sort_by_image_first(rows)))


# ---- filterProperties ---------------------------------------------------------------------------

class Ctx:
    """Memoised per-row location tokens + injected unitFacts().furnishing."""

    def __init__(self, furnishing_of: Callable[[Mapping[str, Any]], Any] | None = None):
        self._furnishing_of = furnishing_of
        self._sector: dict[int, Any] = {}
        self._corridor: dict[int, Any] = {}
        self._locality: dict[int, Any] = {}

    def sector(self, p: dict):
        k = id(p)
        if k not in self._sector:
            self._sector[k] = listing_sector_token(p)
        return self._sector[k]

    def corridor(self, p: dict):
        k = id(p)
        if k not in self._corridor:
            self._corridor[k] = listing_corridor_slug(p)
        return self._corridor[k]

    def locality(self, p: dict):
        k = id(p)
        if k not in self._locality:
            self._locality[k] = listing_locality_slug(p)
        return self._locality[k]

    def furnishing(self, p: dict):
        if self._furnishing_of is None:
            raise RuntimeError("furnishing_of dependency (unitFacts) not provided")
        return self._furnishing_of(p)


def filter_properties(rows: list[dict], filters: Mapping[str, Any], category: str, ctx: Ctx) -> list[dict]:
    result = rows
    f = filters
    if f.get("sector"):
        result = [p for p in result if ctx.sector(p) == f["sector"]]
    if f.get("corridor"):
        result = [p for p in result if ctx.corridor(p) == f["corridor"]]
    if f.get("locality"):
        result = [p for p in result if ctx.locality(p) == f["locality"]]
    q = f.get("q")
    if q:
        needle = q.lower()
        result = [
            p
            for p in result
            if (isinstance(p.get("title"), str) and needle in p["title"].lower())
            or (isinstance(p.get("location"), str) and needle in p["location"].lower())
        ]
    if f.get("propertyType"):
        result = [p for p in result if p.get("propertyType") == f["propertyType"]]
    if f.get("furnishing"):
        result = [p for p in result if ctx.furnishing(p) == f["furnishing"]]
    bedrooms = f.get("bedrooms")
    if bedrooms:
        if bedrooms.endswith("+"):
            mn = int(_INT_PREFIX.match(bedrooms).group(0))
            result = [p for p in result if is_num(p.get("bedrooms")) and p["bedrooms"] >= mn]
        elif bedrooms.endswith("rk"):
            n = int(_INT_PREFIX.match(bedrooms).group(0))
            result = [p for p in result if p.get("bedrooms") == n and is_rk_configuration(p.get("configuration"))]
        else:
            result = [p for p in result if js_string(p.get("bedrooms")) == bedrooms]
    budget = f.get("budget")
    if budget:
        ranges = BUDGET_RANGES_RENT if is_rent_scale(category) else BUDGET_RANGES_SALE
        rng = ranges.get(budget)
        if rng:
            mn, mx = rng

            def ok(p: dict) -> bool:
                v = p.get("priceValue")
                if v is None:
                    v = p.get("rentMonthly")
                if v is None:
                    return False
                return v >= mn and (mx is None or v < mx)

            result = [p for p in result if ok(p)]
    possession = f.get("possession")
    if possession:
        target = {
            "ready-to-move": "Ready to Move",
            "under-construction": "Under Construction",
            "new-launch": "New Launch",
        }.get(possession)
        if target:
            result = [p for p in result if p.get("projectStatus") == target]
    if category == "Sale" and f.get("saleType"):
        result = [p for p in result if p.get("listingType") == f["saleType"]]
    if f.get("golf"):

        def golf(p: dict) -> bool:
            about = p.get("aboutProject") or []
            blob = (p.get("location") or "") + " " + " ".join(js_string(x) for x in about)
            return "golf" in blob.lower()

        result = [p for p in result if golf(p)]
    if category == "Commercial":
        result = [p for p in result if p.get("reclassified") != "residential-in-commercial"]
    if category == "Commercial" and f.get("investmentGrade"):
        result = [p for p in result if (p.get("investmentScore") or 0) >= INVESTMENT_GRADE_THRESHOLD]
    return result


# ---- computeFacets ---------------------------------------------------------------------------

def compute_facets(rows: list[dict]) -> dict:
    type_counts: dict[str, int] = {}
    bedroom_values: set = set()
    rk_values: set = set()
    for p in rows:
        pt = p.get("propertyType")
        if pt:
            type_counts[pt] = type_counts.get(pt, 0) + 1
        b = p.get("bedrooms")
        if is_num(b) and b > 0:
            bedroom_values.add(b)
            if is_rk_configuration(p.get("configuration")):
                rk_values.add(b)
    property_types = [
        {"value": v, "count": c, "label": PROPERTY_TYPE_LABELS.get(v) or v} for v, c in type_counts.items()
    ]
    property_types.sort(key=lambda o: -o["count"])  # stable, like JS sort
    return {"propertyTypes": property_types, "bedrooms": sorted(bedroom_values), "rk": sorted(rk_values)}
