"""Port of reviewListing() (lib/intelligence/publishGate.ts): only the verdict (`indexable`) is needed,
so the non-blocking flags (RERA shape, commercial-plot sanity, no location) are not computed.

`year` is `new Date().getFullYear()` at run time (the oracle pins Date; UTC).
"""

from __future__ import annotations

from typing import Any, Mapping

from .sanitize import COMMERCIAL_TYPES, RESIDENTIAL_CONFIG, competitor_mentions
from .textutil import is_num, js_string, jsre

_READY = jsre(r"ready\s*to\s*move|\brtm\b|\bcompleted?\b|\bdelivered\b|possession\s*(given|done)", True)
_YEAR = jsre(r"\b(20\d{2})\b")


def is_ready_to_move(status: Any) -> bool:
    s = js_string(status)
    if not s.strip():  # kind "unknown" for blank; READY cannot match blank anyway
        return False
    return bool(_READY.search(s))


def review_indexable(p: Mapping[str, Any], year: int) -> bool:
    typ = js_string(p.get("propertyType"))
    beds = p.get("bedrooms")
    bedrooms = beds if is_num(beds) else 0
    has_cfg = bool(
        RESIDENTIAL_CONFIG.search(js_string(p.get("configuration"))) or RESIDENTIAL_CONFIG.search(js_string(p.get("title")))
    )
    if typ in COMMERCIAL_TYPES and (bedrooms > 0 or has_cfg):
        return False

    if is_ready_to_move(p.get("projectStatus")):
        poss = p.get("possession")
        m = _YEAR.search(poss) if isinstance(poss, str) else None
        if m and int(m.group(1)) > year:
            return False

    price = p.get("priceValue") if is_num(p.get("priceValue")) else None
    rent = p.get("rentMonthly") if is_num(p.get("rentMonthly")) else None
    if (price is not None and price <= 0) or (rent is not None and rent <= 0):
        return False

    area = p.get("areaValue") if is_num(p.get("areaValue")) else None
    if area is not None and area <= 0:
        return False

    about = p.get("aboutProject")
    parts = list(about) if isinstance(about, list) else []
    parts.append(p["builderDescription"] if isinstance(p.get("builderDescription"), str) else "")
    parts.append(p["aiSummary"] if isinstance(p.get("aiSummary"), str) else "")
    text = " ".join("" if x is None else js_string(x) for x in parts)  # Array.join: null/undefined -> ""
    if competitor_mentions(text) > 0:
        return False
    return True
