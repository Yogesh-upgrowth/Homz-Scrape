"""The per-listing values lib/listings/filters.ts filterProperties() reads, stored as `site.f`, and the translation of
a filter set into a MongoDB query over them. Exact parity with filterProperties (gated by scripts/check_filter_parity.py
against the site's real TypeScript, and by tests/test_filterkeys.py against the Python port app/siteplan/filters.py).

`f` is computed from the SANITISED row (what the site filters), never from the raw document:
  t type, b bedrooms (number or null), rk RK configuration, v price (priceValue ?? rentMonthly),
  s projectStatus, l listingType, g golf text, i investment grade, r reclassified residential-in-commercial,
  u furnishing (unitFacts), qt lower-cased title, ql lower-cased location.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from .filters import (
    BUDGET_RANGES_RENT,
    BUDGET_RANGES_SALE,
    INVESTMENT_GRADE_THRESHOLD,
    is_num,
    is_rent_scale,
    is_rk_configuration,
)
from .location import js_string

#: query parameters of the filtered listing endpoint, in the site's own names
FILTER_PARAMS = ("q", "type", "bedrooms", "budget", "possession", "saleType", "golf", "investmentGrade",
                 "sector", "corridor", "locality", "furnishing")


def filter_keys(p: Mapping[str, Any], furnishing: Any) -> dict[str, Any]:
    about = p.get("aboutProject") or []
    golf_blob = (p.get("location") or "") + " " + " ".join(js_string(x) for x in about)
    v = p.get("priceValue")
    if v is None:
        v = p.get("rentMonthly")
    beds = p.get("bedrooms")
    out: dict[str, Any] = {
        "t": p.get("propertyType") if isinstance(p.get("propertyType"), str) else None,
        "b": beds if is_num(beds) else None,
        "rk": bool(is_num(beds) and is_rk_configuration(p.get("configuration"))),
        "v": v if is_num(v) else None,
        "s": p.get("projectStatus") if isinstance(p.get("projectStatus"), str) else None,
        "l": p.get("listingType") if isinstance(p.get("listingType"), str) else None,
        "g": "golf" in golf_blob.lower(),
        "i": (p.get("investmentScore") or 0) >= INVESTMENT_GRADE_THRESHOLD,
        "r": p.get("reclassified") == "residential-in-commercial",
        "u": furnishing if isinstance(furnishing, str) else None,
    }
    if isinstance(p.get("title"), str):
        out["qt"] = p["title"].lower()
    if isinstance(p.get("location"), str):
        out["ql"] = p["location"].lower()
    return out


_TOKEN = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,59}$")
_BEDS_INT = re.compile(r"^(0|[1-9]\d{0,2})$")
_BEDS_FLOAT = re.compile(r"^(0|[1-9]\d{0,2})\.\d*[1-9]$")
_BEDS_PLUS = re.compile(r"^(\d{1,3})\+$")
_BEDS_RK = re.compile(r"^(\d{1,3})rk$")
_POSSESSION = {"ready-to-move": "Ready to Move", "under-construction": "Under Construction", "new-launch": "New Launch"}
MAX_Q = 80
MIN_Q = 1


def normalise(raw: Mapping[str, str]) -> dict[str, str]:
    """Canonical form of a filter set (also the CDN cache key): known keys only, trimmed, `q` lower-cased,
    default/empty values dropped, boolean filters reduced to "1"."""
    out: dict[str, str] = {}
    for k in FILTER_PARAMS:
        v = (raw.get(k) or "").strip()
        if not v:
            continue
        if k in ("golf", "investmentGrade"):
            if v == "1":
                out[k] = "1"
            continue
        out[k] = v.lower() if k == "q" else v
    return out


def valid(params: Mapping[str, str]) -> str | None:
    """None when the filter set is acceptable, else the reason (HTTP 400). Values the site would simply match nothing
    for (an unknown bedroom string) are NOT errors: they give an empty result like filterProperties does."""
    q = params.get("q")
    if q is not None and not (MIN_Q <= len(q) <= MAX_Q):
        return f"q must be {MIN_Q}-{MAX_Q} characters"
    for k in ("type", "sector", "corridor", "locality", "furnishing", "saleType", "budget", "possession"):
        v = params.get(k)
        if v is not None and not _TOKEN.match(v.lower()):
            return f"bad {k}"
    b = params.get("bedrooms")
    if b is not None and len(b) > 8:
        return "bad bedrooms"
    return None


def mongo_filter(category: str, params: Mapping[str, str]) -> dict[str, Any] | None:
    """Conditions (AND) over the stored `site.*` fields equal to filterProperties(sorted, params, category).
    None means the filter set can match nothing (empty result without asking Mongo)."""
    conds: list[dict[str, Any]] = []
    if params.get("sector"):
        conds.append({"site.sector": params["sector"]})
    if params.get("corridor"):
        conds.append({"site.corridor": params["corridor"]})
    if params.get("locality"):
        conds.append({"site.locality": params["locality"]})
    if params.get("q"):
        esc = re.escape(params["q"].lower())
        conds.append({"$or": [{"site.f.qt": {"$regex": esc}}, {"site.f.ql": {"$regex": esc}}]})
    if params.get("type"):
        conds.append({"site.f.t": params["type"]})
    if params.get("furnishing"):
        conds.append({"site.f.u": params["furnishing"]})
    b = params.get("bedrooms")
    if b:
        if b.endswith("+"):
            m = _BEDS_PLUS.match(b)
            if not m:
                return None
            conds.append({"site.f.b": {"$gte": int(m.group(1))}})
        elif b.endswith("rk"):
            m = _BEDS_RK.match(b)
            if not m:
                return None
            conds.append({"site.f.b": int(m.group(1)), "site.f.rk": True})
        elif _BEDS_INT.match(b):
            conds.append({"site.f.b": int(b)})
        elif _BEDS_FLOAT.match(b):
            conds.append({"site.f.b": float(b)})
        else:
            return None
    budget = params.get("budget")
    if budget:
        rng = (BUDGET_RANGES_RENT if is_rent_scale(category) else BUDGET_RANGES_SALE).get(budget)
        if rng:  # an unknown key filters nothing, as in filterProperties
            lo, hi = rng
            conds.append({"site.f.v": {"$gte": lo, **({"$lt": hi} if hi is not None else {})}})
    pos = params.get("possession")
    if pos and pos in _POSSESSION:
        conds.append({"site.f.s": _POSSESSION[pos]})
    if category == "Sale" and params.get("saleType"):
        conds.append({"site.f.l": params["saleType"]})
    if params.get("golf"):
        conds.append({"site.f.g": True})
    if category == "Commercial":
        conds.append({"site.f.r": False})
        if params.get("investmentGrade"):
            conds.append({"site.f.i": True})
    flt: dict[str, Any] = {}
    for c in conds:
        for k, v in c.items():
            if k in flt:  # two conditions on one key (cannot happen with the keys above except via $and)
                flt.setdefault("$and", []).append({k: v})
            else:
                flt[k] = v
    return flt
