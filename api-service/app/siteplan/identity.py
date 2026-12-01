"""unitFingerprint, completeness, sectorNumberFrom (lib/listings/identity.ts)."""

from __future__ import annotations

import re
from typing import Any, Mapping

from .textutil import is_num, js_round, js_str, js_string, js_trim, jsre

_NORM_NONALNUM = re.compile(r"[^a-z0-9]+")


def norm(v: Any) -> str:
    return js_trim(_NORM_NONALNUM.sub(" ", js_string(v).lower()))


_NOISE = {
    "the", "a", "an", "apartment", "apartments", "flat", "flats", "residency", "residences", "residence",
    "society", "project", "tower", "towers", "phase", "sector", "sec", "gurgaon", "gurugram", "haryana",
    "india", "sale", "rent", "for", "in", "at", "bhk", "rk", "sq", "ft", "sqft", "yard", "yards", "unit",
    "units", "property", "house", "floor", "builder", "independent",
}
_SECTOR_PHRASE = jsre(r"\bsec(?:tor)?[\s.-]*[0-9]{1,3}\s*[a-d]?\b", True)
_ALL_DIGITS = re.compile(r"^\d+$", re.A)
_SECTOR_NUM = jsre(r"\bsec(?:tor)?[\s.-]*([0-9]{1,3}\s*[a-d]?)\b", True)
_PROJECT_SOC_BLD = jsre(r"project|society|building", True)
_WS_ALL = jsre(r"\s+")


def significant_tokens(value: str) -> list[str]:
    s = _SECTOR_PHRASE.sub(" ", norm(value))
    return [t for t in s.split(" ") if t and t not in _NOISE and not _ALL_DIGITS.match(t)]


def sector_number_from(text: Any) -> str | None:
    m = _SECTOR_NUM.search(js_string(text))
    if not m:
        return None
    return _WS_ALL.sub("", m.group(1)).lower()


def unit_fingerprint(p: Mapping[str, Any]) -> str | None:
    explicit = None
    for s in p.get("specifications") or []:
        h = (s.get("heading") if isinstance(s, dict) else None) or ""
        if _PROJECT_SOC_BLD.search(js_str(h)):
            explicit = s.get("value")
            break
    society = significant_tokens(explicit or p.get("title") or "")[:4]
    sector = sector_number_from(p.get("location")) or sector_number_from(p.get("title"))
    beds = p.get("bedrooms")
    bedrooms = js_str(beds) if beds is not None else ""
    typ = norm(p.get("propertyType"))
    av = p.get("areaValue")
    area = js_str(js_round(av / 25) * 25) if is_num(av) and av > 0 else ""
    society_is_specific = len(society) >= 2
    if not sector and not society_is_specific:
        return None
    if not bedrooms and not area:
        return None
    if not sector and not area:
        return None
    return "|".join(["-".join(society), sector or "", typ, bedrooms, area])


def completeness(p: Mapping[str, Any]) -> int:
    score = 0
    imgs = p.get("images")
    if isinstance(imgs, list) and imgs:
        score += min(len(imgs), 8) * 2
    if _truthy(p.get("priceValue")) or _truthy(p.get("rentMonthly")):
        score += 6
    if _truthy(p.get("areaValue")):
        score += 4
    if _truthy(p.get("reraId")):
        score += 4
    if _truthy(p.get("possession")):
        score += 2
    am = p.get("amenities")
    if isinstance(am, list) and am:
        score += 2
    sp = p.get("specifications")
    if isinstance(sp, list):
        score += min(len(sp), 6)
    if _truthy(p.get("updatedAt")):
        score += 1
    return score


def _truthy(v: Any) -> bool:
    if v is None or v is False or v == 0 or v == "":
        return False
    if isinstance(v, float) and v != v:
        return False
    return True
