"""Port of the listing side of lib/intelligence/dataQuality.ts (sanitizeListing, isProjectRecord)."""

from __future__ import annotations

import json
from typing import Any, Mapping

from .textutil import collapse_ws2, is_num, js_string, js_trim, jsre

_COMPETITORS = [
    jsre(r"\bsquare[\s-]?yards?\b", True),
    jsre(r"\bmagic[\s-]?bricks?\b", True),
    jsre(r"\b99\s?acres\b", True),
    jsre(r"\bhousing\.com\b", True),
    jsre(r"\bno[\s-]?broker\b", True),
    jsre(r"\bprop[\s-]?tiger\b", True),
    jsre(r"\bcommon[\s-]?floor\b", True),
    jsre(r"\bmakaan\b", True),
    jsre(r"\bquikr\b", True),
    jsre(r"\bolx\b", True),
]
_SENTENCE_SPLIT = jsre(r"(?<=[.!?])\s+")


def competitor_mentions(text: str | None) -> int:
    """Number of competitor patterns found (the site only ever tests length > 0)."""
    if not text:
        return 0
    return sum(1 for r in _COMPETITORS if r.search(text))


def strip_competitor_prose(text: str | None) -> str | None:
    if not text:
        return None
    parts = _SENTENCE_SPLIT.split(text)
    kept = [s for s in parts if competitor_mentions(s) == 0]
    out = js_trim(collapse_ws2(" ".join(kept)))
    return out if len(out) > 0 else None


def strip_competitor_paragraphs(paragraphs: Any) -> list[str]:
    if not isinstance(paragraphs, list):
        return []
    out = []
    for p in paragraphs:
        s = strip_competitor_prose(p) if (p is None or isinstance(p, str)) else None
        if s and js_trim(s):
            out.append(s)
    return out


def _differs(nxt: Any, orig: Any) -> bool:
    """`next !== v`: by value for strings and null, by identity for objects."""
    if isinstance(orig, str) or nxt is None or orig is None:
        return nxt != orig
    return nxt is not orig


def strip_competitor_deep(value: Any) -> Any:
    """Returns the same object when nothing changed (identity matters, as in the TS)."""
    if isinstance(value, str):
        if competitor_mentions(value) == 0:
            return value
        return strip_competitor_prose(value)
    if isinstance(value, list):
        changed = False
        out: list[Any] = []
        for item in value:
            nxt = strip_competitor_deep(item)
            if _differs(nxt, item):
                changed = True
            if nxt is None:
                continue
            if isinstance(nxt, dict) and len(nxt) == 0:
                continue
            out.append(nxt)
        return out if changed else value
    if isinstance(value, dict):
        changed = False
        out_d: dict[str, Any] = {}
        for key, v in value.items():
            nxt = strip_competitor_deep(v)
            if _differs(nxt, v):
                changed = True
            if nxt is None and isinstance(v, str):
                return None
            if isinstance(v, list) and len(v) > 0 and isinstance(nxt, list) and len(nxt) == 0:
                return None
            out_d[key] = nxt
        return out_d if changed else value
    return value


COMMERCIAL_TYPES = {"office", "retail_shop", "showroom", "warehouse", "co_working"}
RESIDENTIAL_CONFIG = jsre(r"\b\d+\s*(?:BHK|RK)\b", True)

_RES_TYPES = [
    (jsre(r"\bpenthouse\b", True), "penthouse"),
    (jsre(r"\bvilla\b", True), "villa"),
    (jsre(r"\bbuilder\s*floor\b", True), "builder_floor"),
    (jsre(r"\bindependent\s*(house|kothi)\b", True), "independent_house"),
    (jsre(r"\bstudio\b", True), "studio"),
    (jsre(r"\b(flat|apartment)\b", True), "apartment"),
]


def _residential_type_from_title(title: Any) -> str | None:
    t = js_string(title)
    for rx, name in _RES_TYPES:
        if rx.search(t):
            return name
    return None


def classify_listing(p: Mapping[str, Any]) -> tuple[bool, str | None]:
    """(misclassified, correctedType)"""
    typ = js_string(p.get("propertyType"))
    if typ not in COMMERCIAL_TYPES:
        return False, None
    beds = p.get("bedrooms")
    has_beds = is_num(beds) and beds >= 1
    has_cfg = bool(
        RESIDENTIAL_CONFIG.search(js_string(p.get("configuration"))) or RESIDENTIAL_CONFIG.search(js_string(p.get("title")))
    )
    if not has_beds and not has_cfg:
        return False, None
    return True, _residential_type_from_title(p.get("title"))


_SCO_RE = jsre(r"\bSCO\b|\bshop[\s-]*cum[\s-]*office\b", True)


def looks_like_sco(p: Mapping[str, Any]) -> bool:
    if js_string(p.get("propertyType")) in COMMERCIAL_TYPES:
        return False
    beds = p.get("bedrooms")
    if is_num(beds) and beds >= 1:
        return False
    if RESIDENTIAL_CONFIG.search(js_string(p.get("configuration"))):
        return False
    if RESIDENTIAL_CONFIG.search(js_string(p.get("title"))):
        return False
    return bool(_SCO_RE.search(js_string(p.get("title")))) or bool(_SCO_RE.search(js_string(p.get("configuration"))))


_SOHNA_LOC = jsre(r"\bsohna\b(?!\s+road)", True)
_SECTOR_IN_LOC = jsre(r"\bsec(?:tor)?[\s.-]*([0-9]{1,3})\b", True)


def sohna_sector_location(p: Mapping[str, Any]) -> str | None:
    loc = js_string(p.get("location"))
    if _SOHNA_LOC.search(loc):
        return None
    m = _SECTOR_IN_LOC.search(loc)
    if not m:
        return None
    n = m.group(1)
    about = p.get("aboutProject")
    parts = [p.get("title")] + (about if isinstance(about, list) else [])
    prose = " ".join(js_string(x) for x in parts if x)  # .filter(Boolean).join(" ")
    sohna_sector = jsre(
        rf"\bsohna\s+sec(?:tor)?[\s.-]*{n}\b|\bsec(?:tor)?[\s.-]*{n}\s*,?\s*sohna\b(?!\s+road)", True
    )
    return f"Sector {n}, Sohna" if sohna_sector.search(prose) else None


_OWNER_LABEL = jsre("^\\s*posted\\s+by\\s+(?:owner|agent|dealer|broker|builder)\\s*[|:–-]\\s*", True)
_OWNER_LABEL_ANY = jsre("posted\\s+by\\s+(?:owner|agent|dealer|broker|builder)\\s*[|:–-]", True)
_PHONE = jsre(r"(?<![0-9A-Za-z])(?:\+?91[\s-]?)?[6-9]\d{9}(?![0-9A-Za-z])")
_EMAIL = jsre(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def has_owner_contact(text: str | None) -> bool:
    if not text:
        return False
    return bool(_OWNER_LABEL_ANY.search(text) or _PHONE.search(text) or _EMAIL.search(text))


def scrub_owner_contact(value: Any) -> Any:
    """Strips the owner label; None when the text carries a phone number or email."""
    if isinstance(value, str):
        text = _OWNER_LABEL.sub("", value, count=1)
        if _PHONE.search(text) or _EMAIL.search(text):
            return None
        return value if text == value else js_trim(text)
    if isinstance(value, list):
        changed = False
        out: list[Any] = []
        for item in value:
            nxt = scrub_owner_contact(item)
            if _differs(nxt, item):
                changed = True
            if nxt is not None and nxt != "":
                out.append(nxt)
        return out if changed else value
    if isinstance(value, dict):
        changed = False
        out_d: dict[str, Any] = {}
        for k, v in value.items():
            nxt = scrub_owner_contact(v)
            if nxt is None and v is not None:
                return None
            if _differs(nxt, v):
                changed = True
            out_d[k] = nxt
        return out_d if changed else value
    return value


_LISTING_TEXT_FIELDS = ("aboutProject", "builderDescription", "specifications", "amenities", "masterPlan", "aiSummary")
_OWNER_TEXT_FIELDS = ("aboutProject", "builderDescription", "specifications", "amenities", "aiSummary")
_BARE_NUMBER = jsre(r"^\d[\d,]*(\.\d+)?$")


def _stringify(v: Any) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def _has_unlabelled_rate(p: Mapping[str, Any]) -> bool:
    rent = p.get("rentMonthly")
    if rent is not None and is_num(rent) and rent > 0:
        return False
    pv = p.get("priceValue")
    if not is_num(pv) or not (pv > 0 and pv < 100000):
        return False
    if not _BARE_NUMBER.search(js_trim(js_string(p.get("price")))):
        return False
    typ = js_trim(js_string(p.get("propertyType"))).lower()
    beds = p.get("bedrooms")
    area = p.get("areaValue")
    return (
        not (is_num(beds) and beds > 0)
        and not js_trim(js_string(p.get("configuration")))
        and not (is_num(area) and area > 0)
        and (typ == "" or typ == "other")
    )


def sanitize_listing(p: dict[str, Any]) -> dict[str, Any]:
    misclassified, corrected = classify_listing(p)
    unlabelled = _has_unlabelled_rate(p)
    sco = looks_like_sco(p)
    sohna = sohna_sector_location(p)

    dirty = []
    for f in _LISTING_TEXT_FIELDS:
        v = p.get(f)
        if v is None:
            continue
        if competitor_mentions(_stringify(v)) > 0:
            dirty.append(f)
    owner_dirty = []
    for f in _OWNER_TEXT_FIELDS:
        v = p.get(f)
        if v is None:
            continue
        if has_owner_contact(_stringify(v)):
            owner_dirty.append(f)

    if not misclassified and not sco and not sohna and not unlabelled and not dirty and not owner_dirty:
        return p

    nxt = dict(p)
    if sco:
        nxt["propertyType"] = "retail_shop"
        nxt["isCommercial"] = True
        nxt["reclassified"] = "commercial-in-residential"
    if sohna:
        nxt["location"] = sohna
    if unlabelled:
        nxt["price"] = ""
        nxt.pop("priceValue", None)
    if misclassified:
        if corrected is None:
            nxt.pop("propertyType", None)
        else:
            nxt["propertyType"] = corrected
        nxt["isCommercial"] = False
        nxt["reclassified"] = "residential-in-commercial"

    for field in dirty:
        if field == "aboutProject":
            nxt["aboutProject"] = (
                strip_competitor_paragraphs(p["aboutProject"]) if isinstance(p.get("aboutProject"), list) else None
            )
        elif field == "builderDescription":
            bd = p.get("builderDescription")
            nxt["builderDescription"] = strip_competitor_prose(bd) if isinstance(bd, str) else None
        elif field == "aiSummary":
            nxt["aiSummary"] = strip_competitor_prose(p.get("aiSummary"))
        elif field in ("specifications", "amenities", "masterPlan"):
            nxt[field] = strip_competitor_deep(p.get(field))

    for field in owner_dirty:
        nxt[field] = scrub_owner_contact(nxt.get(field))
    return nxt


def is_project_record(p: Mapping[str, Any]) -> bool:
    typ = js_trim(js_string(p.get("propertyType"))).lower()
    beds, area, pv, rent = p.get("bedrooms"), p.get("areaValue"), p.get("priceValue"), p.get("rentMonthly")
    return (
        not (is_num(beds) and beds > 0)
        and not js_trim(js_string(p.get("configuration")))
        and not (is_num(area) and area > 0)
        and not (is_num(pv) and pv > 0)
        and not (is_num(rent) and rent > 0)
        and (typ == "" or typ == "other")
    )
