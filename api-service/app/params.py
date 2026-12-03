"""Allow-listed query parameters, validation and canonical (normalised) query strings.

One filter combination must be one cache entry (spec 4.2 / 5.1): names are
allow-listed, values lower-cased and validated, defaults dropped, keys sorted.
`canonical_query()` produces that form; the routes 308-redirect any other
spelling to it so the CDN never stores two entries for the same answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlencode

from app.config import Settings
from app.errors import ApiError
from app.vendor import listings_feed as LF
from app.vendor.enums import City, PossessionStatus, PropertyType

CATEGORY_SLUGS = {"sale": "Sale", "rent": "Rent", "commercial": "Commercial", "pg": "Pg"}
KIND_SLUGS = {"residential": "Residential", "commercial": "Commercial"}

PROPERTY_PARAMS = ("city", "locality", "sector", "type", "bedrooms", "minPrice", "maxPrice", "sort", "page", "limit")
PROJECT_PARAMS = ("city", "sector", "status", "sort", "page", "limit")
PROPERTY_SORTS = ("rank", "price_asc", "price_desc", "newest")
PROJECT_SORTS = ("rank", "newest")

_CITY_ALIASES: dict[str, str] = {c.value: c.value for c in City}
_CITY_ALIASES.update({"ggn": "gurgaon", "gnoida": "greater_noida", "greater-noida": "greater_noida"})
_PTYPES = {p.value for p in PropertyType}
_STATUSES = {s.value for s in PossessionStatus if s is not PossessionStatus.UNKNOWN}
_SECTOR_RE = re.compile(r"^(?:sector[\s_-]*)?(\d{1,3})[\s_-]*([a-z])?$")
_BEDROOMS_RE = re.compile(r"^(\d{1,2})(\+|rk)?$")
MAX_PRICE_VALUE = 10**12


def listing_types_for(category: str) -> list[str]:
    return sorted(t.value for t in LF.CATEGORY_LISTING_TYPES[CATEGORY_SLUGS[category]])


@dataclass(frozen=True)
class ListQuery:
    city: str | None = None
    locality: str | None = None
    sector: str | None = None  # stored form, e.g. "Sector 82A"
    type: str | None = None
    bedrooms: str | None = None
    min_price: int | None = None
    max_price: int | None = None
    status: str | None = None
    sort: str = "rank"
    page: int = 1
    limit: int = 20


def _bad(msg: str) -> ApiError:
    return ApiError(400, "INVALID_PARAMETER", msg)


def _check_names(raw: Mapping[str, str], allowed: tuple[str, ...]) -> None:
    unknown = sorted(set(raw) - set(allowed))
    if unknown:
        raise _bad(f"Unknown query parameter(s): {', '.join(unknown)}")


def _int(name: str, value: str, lo: int, hi: int) -> int:
    if not re.fullmatch(r"\d{1,12}", value):
        raise _bad(f"{name} must be a non-negative integer")
    n = int(value)
    if not lo <= n <= hi:
        raise _bad(f"{name} must be between {lo} and {hi}")
    return n


def normalise_sector(value: str) -> str:
    m = _SECTOR_RE.match(value.strip().lower())
    if not m:
        raise _bad("sector must look like '82', '82a' or 'sector-82a'")
    return f"Sector {int(m.group(1))}{(m.group(2) or '').upper()}"


def _common(raw: Mapping[str, str], settings: Settings, sorts: tuple[str, ...]) -> dict:
    out: dict = {}
    if (v := raw.get("city", "").strip().lower()):
        if v not in _CITY_ALIASES:
            raise _bad("Unknown city")
        out["city"] = _CITY_ALIASES[v]
    if (v := raw.get("sector", "").strip()):
        out["sector"] = normalise_sector(v)
    sort = raw.get("sort", "rank").strip().lower() or "rank"
    if sort not in sorts:
        raise _bad(f"sort must be one of: {', '.join(sorts)}")
    out["sort"] = sort
    page = _int("page", raw.get("page", "1") or "1", 1, 10**6)
    limit = _int("limit", raw.get("limit", str(settings.default_page_size)) or str(settings.default_page_size), 1, settings.max_page_size)
    if (page - 1) * limit > settings.max_skip:
        raise _bad("page is too deep; narrow the filters instead")
    out["page"], out["limit"] = page, limit
    return out


def parse_property_query(raw: Mapping[str, str], settings: Settings) -> ListQuery:
    _check_names(raw, PROPERTY_PARAMS)
    c = _common(raw, settings, PROPERTY_SORTS)
    if (v := raw.get("locality", "").strip()):
        if len(v) > 80:
            raise _bad("locality too long")
        c["locality"] = v.lower()
    if (v := raw.get("type", "").strip().lower()):
        if v not in _PTYPES:
            raise _bad("Unknown property type")
        c["type"] = v
    if (v := raw.get("bedrooms", "").strip().lower()):
        if not _BEDROOMS_RE.match(v):
            raise _bad("bedrooms must look like '3', '4+' or '1rk'")
        c["bedrooms"] = v
    if (v := raw.get("minPrice", "").strip()):
        c["min_price"] = _int("minPrice", v, 0, MAX_PRICE_VALUE)
    if (v := raw.get("maxPrice", "").strip()):
        c["max_price"] = _int("maxPrice", v, 0, MAX_PRICE_VALUE)
    if c.get("min_price") is not None and c.get("max_price") is not None and c["min_price"] > c["max_price"]:
        raise _bad("minPrice must not exceed maxPrice")
    return ListQuery(**c)


def parse_project_query(raw: Mapping[str, str], settings: Settings) -> ListQuery:
    _check_names(raw, PROJECT_PARAMS)
    c = _common(raw, settings, PROJECT_SORTS)
    if (v := raw.get("status", "").strip().lower()):
        if v not in _STATUSES:
            raise _bad("Unknown status")
        c["status"] = v
    return ListQuery(**c)


def canonical_query(raw: Mapping[str, str], settings: Settings, *, projects: bool = False) -> str:
    """Normalised query string: lower-cased, validated, defaults dropped, keys sorted."""
    q = parse_project_query(raw, settings) if projects else parse_property_query(raw, settings)
    pairs: dict[str, str] = {}

    def put(key: str, val: object, default: object = None) -> None:
        if val is not None and val != default:
            pairs[key] = str(val)

    # Re-emit the *user-facing* spelling, not the stored form, so the result is idempotent.
    city = raw.get("city", "").strip().lower()
    if city:
        put("city", _CITY_ALIASES[city])
    if q.sector:
        put("sector", q.sector.replace("Sector ", "").lower())
    put("locality", q.locality)
    put("type", q.type)
    put("bedrooms", q.bedrooms)
    put("minPrice", q.min_price)
    put("maxPrice", q.max_price)
    put("status", q.status)
    put("sort", q.sort, "rank")
    put("page", q.page, 1)
    put("limit", q.limit, settings.default_page_size)
    return urlencode(sorted(pairs.items()))


def raw_query_string(raw: Mapping[str, str]) -> str:
    return urlencode(list(raw.items()))
