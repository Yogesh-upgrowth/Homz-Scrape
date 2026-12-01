r"""City-level comparison values the hub market report (lib/listings/hubReport.ts buildHubReport) reads
from the WHOLE segment: `vsCity`, the median of the category's basis (per sq ft for sale, monthly
rent for rent) over the city's distinct residential units in one cut (a BHK count or builder
floors), when at least MIN_COMPARABLES (8) units carry one.

Everything else the report reads is slice-shaped (the hub's own rows, its sector or locality, the
other category's rows of the same hub) and is served as a slice, not stored here.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable

from .filters import is_num
from .location import WS, js_string

MIN_MEDIAN = 3
MIN_COMPARABLES = 8
MIN_SQFT_PER_BEDROOM = 120
MAX_SQFT_PER_BEDROOM = 4000

_S = "[" + WS + "]"
_SQFT = re.compile(r"sq\.?" + _S + r"*ft|sqft|square" + _S + r"*fee?t", re.I | re.A)
_OTHER_UNIT = re.compile(r"sq\.?" + _S + r"*(yd|yard|m)|sqyd|sqm|acre|gaj|bigha|marla|kanal", re.I | re.A)

#: the cuts the hub pages use: sector x BHK hubs (1..4 BHK) and the locality builder-floor hubs
CUTS = [{"key": "bhk:%d" % n, "bhk": n, "propertyType": None} for n in (1, 2, 3, 4)] + [
    {"key": "type:builder_floor", "bhk": None, "propertyType": "builder_floor"}
]


def js_round(x: float) -> int:
    return math.floor(x + 0.5)


def positive(v: Any):
    return v if is_num(v) and v > 0 else None


def confirmed_sqft(p: dict):
    area = positive(p.get("areaValue"))
    if area is None:
        return None
    text = p.get("size") if isinstance(p.get("size"), str) else ""
    if not _SQFT.search(text):
        return None
    if _OTHER_UNIT.search(text):
        return None
    return area


def _js_number(v: Any) -> float:
    if is_num(v):
        return float(v)
    if v is None:
        return 0.0
    try:
        return float(str(v).strip() or 0)
    except ValueError:
        return float("nan")


def implausible_size_for_bedrooms(bedrooms: Any, sqft: float) -> bool:
    n = _js_number(bedrooms)
    if n != n or n in (math.inf, -math.inf) or n < 1:
        return False
    per_bed = sqft / n
    return per_bed < MIN_SQFT_PER_BEDROOM or per_bed > MAX_SQFT_PER_BEDROOM


def psf_of(p: dict):
    if p.get("propertyType") == "plot":
        return None
    price = positive(p.get("priceValue"))
    area = confirmed_sqft(p)
    if not price or not area:
        return None
    if implausible_size_for_bedrooms(p.get("bedrooms"), area):
        return None
    return js_round(price / area)


def price_of(p: dict, category: str):
    if category == "Rent":
        v = positive(p.get("rentMonthly"))
        return v if v is not None else positive(p.get("priceValue"))
    return positive(p.get("priceValue"))


def median(values: list):
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else js_round((s[mid - 1] + s[mid]) / 2)


def unit_key(p: dict, society: str | None, floor_number: Any) -> str:
    sq = confirmed_sqft(p)
    if sq is None:
        sq = positive(p.get("areaValue"))
    pr = positive(p.get("priceValue"))
    if pr is None:
        pr = positive(p.get("rentMonthly"))
    return "|".join(
        [
            (society or "").strip(WS).lower(),
            js_string(p.get("bedrooms")),
            js_string(p.get("propertyType")),
            "" if sq is None else js_string(sq),
            "" if pr is None else js_string(pr),
            "" if floor_number is None else js_string(floor_number),
        ]
    )


def in_cut(p: dict, cut: dict) -> bool:
    if cut["bhk"] is not None and js_string(p.get("bedrooms")) != str(cut["bhk"]):
        return False
    if cut["propertyType"] and p.get("propertyType") != cut["propertyType"]:
        return False
    return True


def city_cuts(
    sorted_rows: list[dict],
    category: str,
    society_of: Callable[[dict], str | None],
    floor_number_of: Callable[[dict], Any],
) -> dict[str, Any] | None:
    """{cut key: {"cityValue", "cityCount"} | None}; None overall for categories without hub reports.

    Mirrors buildHubReport: units = residential rows, the first of each unit key in segment order;
    values are the basis of the units in the cut; reported only with >= 8 of them (the report also
    needs the hub's own cut median, which is page-side)."""
    if category not in ("Sale", "Rent"):
        return None
    seen: set = set()
    units: list = []
    for p in sorted_rows:
        if p.get("isCommercial"):
            continue
        k = unit_key(p, society_of(p), floor_number_of(p))
        if k in seen:
            continue
        seen.add(k)
        units.append(p)
    basis = (lambda p: price_of(p, category)) if category == "Rent" else psf_of
    out: dict = {}
    for cut in CUTS:
        values = [v for p in units if in_cut(p, cut) and (v := basis(p)) is not None]
        m = median(values) if len(values) >= MIN_COMPARABLES else None
        out[cut["key"]] = {"cityValue": m, "cityCount": len(values)} if m is not None else None
    return out
