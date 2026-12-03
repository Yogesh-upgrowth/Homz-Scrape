"""Port of lib/listings/unitFacts.ts (unitFacts, floorLabel, hasDistinguishingFacts)."""

from __future__ import annotations

import re
from typing import Any, Mapping

from .textutil import (
    collapse_ws,
    is_finite_num,
    js_parse_float,
    js_parse_int,
    js_round,
    js_str,
    js_string,
    js_trim,
    jsre,
)

ORDINAL_WORDS = {
    "ground": 0, "upper ground": 0, "lower ground": 0, "stilt": 0,
    "basement": -1, "lower basement": -2, "upper basement": -1,
}
_FLOOR_NUM = jsre(r"^(-?\d{1,3})(?:st|nd|rd|th)?$")


def _num(v: Any) -> float | int | None:
    return v if is_finite_num(v) else None


def _rows(p: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for s in p.get("specifications") or []:
        if not isinstance(s, dict):
            h, v = "", ""
        else:
            h = collapse_ws(js_trim(js_string(s.get("heading"))).lower())
            v = js_trim(js_string(s.get("value")))
        if h and v and h not in out:
            out[h] = v
    return out


def _floor_number(token: str) -> int | None:
    t = js_trim(token).lower()
    if t in ORDINAL_WORDS:
        return ORDINAL_WORDS[t]
    m = _FLOOR_NUM.search(t)
    return int(m.group(1)) if m else None


_FLOOR_A = jsre(r"^(.+?)\s*\(\s*out of\s*(\d{1,3})\s*floors?\s*\)$", True)
_FLOOR_B = jsre(r"^(.+?)\s+of\s+(\d{1,3})\s*floors?$", True)


def floor_from(value: str, property_type: Any, has_society: bool) -> dict | None:
    v = js_trim(collapse_ws(value))
    m = _FLOOR_A.search(v) or _FLOOR_B.search(v)
    n = _floor_number(m.group(1) if m else v)
    if n is None or n > 120:
        return None
    total = int(m.group(2)) if m else None
    if total is not None and (total < n or total > 120):
        total = None
    if total is not None and total == n and total <= 4 and property_type == "apartment" and has_society:
        total = None
    return {"number": n, "total": total}


_AREA = jsre(
    r"([\d,]+(?:\.\d+)?)\s*(sq\.?\s*f(?:ee)?t\.?|sqft|sq\.?\s*y(?:ar)?ds?\.?|sqyrd|sq\.?\s*m(?:et(?:re|er))?s?\.?|sqm)", True
)
_UNIT_STRIP = jsre(r"[\s.]")
_UNIT_Y = jsre(r"^sqy|yd")
_UNIT_M = jsre(r"^sqm")


def area_sqft_from(value: str) -> int | None:
    m = _AREA.search(value)
    if not m:
        return None
    n = js_parse_float(m.group(1).replace(",", ""))
    if not (n == n) or n in (float("inf"), float("-inf")) or n <= 0:
        return None
    unit = _UNIT_STRIP.sub("", m.group(2).lower())
    sqft = n * 9 if _UNIT_Y.search(unit) else n * 10.7639 if _UNIT_M.search(unit) else n
    rounded = js_round(sqft)
    return rounded if 50 <= rounded <= 100000 else None


FURNISHING = {
    "furnished": "Furnished", "fully furnished": "Furnished", "full": "Furnished",
    "semi-furnished": "Semi-furnished", "semi furnished": "Semi-furnished", "semi": "Semi-furnished",
    "unfurnished": "Unfurnished",
}


def furnishing_from(v: str | None) -> str | None:
    if not v:
        return None
    return FURNISHING.get(js_trim(v).lower())


_DIRECTIONS = ["north", "south", "east", "west"]
_NON_ALPHA = re.compile(r"[^a-z]+")


def facing_from(v: str | None) -> str | None:
    if not v:
        return None
    words = [w for w in _NON_ALPHA.split(v.lower().replace("facing", " ")) if w in _DIRECTIONS]
    if len(words) == 0 or len(words) > 2:
        return None
    return "-".join(w[0].upper() + w[1:] for w in words)


_IMPOSSIBLE_VIEWS = jsre(r"\b(beach|sea|creek|ocean|river|mountain)\b", True)
_VIEW_SUFFIX = jsre(r"\s+view$", True)
_GOLF_VIEW = jsre(r"^golf course view$", True)


def view_from(v: str | None) -> str | None:
    if not v or _IMPOSSIBLE_VIEWS.search(v):
        return None
    clean = js_trim(_VIEW_SUFFIX.sub("", v, count=1))
    if not clean:
        return None
    return _GOLF_VIEW.sub("Golf course view", f"{clean} view", count=1)


_BATH = jsre(r"^(\d{1,2})\+?\s*bath", True)


def bathrooms_from(v: str | None) -> int | None:
    m = _BATH.search(v) if v else None
    return int(m.group(1)) if m else None


_COVERED = jsre(r"(\d+)\s*covered", True)
_OPEN = jsre(r"(\d+)\s*open", True)


def parking_from(v: str | None) -> dict | None:
    if not v:
        return None
    covered, op = _COVERED.search(v), _OPEN.search(v)
    if not covered and not op:
        return None
    return {"covered": int(covered.group(1)) if covered else 0, "open": int(op.group(1)) if op else 0}


MONTH_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
_ZERO = jsre(r"^zero|^no deposit")
_MONTHS = jsre(r"^(\w+)\s*months?$")
_INR = jsre("₹?\\s*([\\d,.]+)\\s*(l|lakh|lac|k|cr)?\\b")
_L = jsre(r"^l")


def deposit_from(v: str | None) -> dict | None:
    if not v:
        return None
    s = js_trim(v).lower()
    if _ZERO.search(s):
        return {"months": 0}
    mm = _MONTHS.search(s)
    if mm:
        w = mm.group(1)
        n = MONTH_WORDS[w] if w in MONTH_WORDS else js_parse_int(w)
        return {"months": int(n)} if (n == n and 0 < n <= 12) else None
    mi = _INR.search(s)
    if mi:
        base = js_parse_float(mi.group(1).replace(",", ""))
        unit = mi.group(2)
        mult = 1e7 if unit == "cr" else 1e5 if (unit and _L.search(unit)) else 1e3 if unit == "k" else 1
        if base != base:
            return None
        value = js_round(base * mult)
        return {"inr": value} if value > 0 else None
    return None


_AGE = jsre(r"construction|years", True)


def age_from(v: str | None) -> str | None:
    if not v:
        return None
    s = js_trim(v)
    return s[0].upper() + s[1:].lower() if _AGE.search(s) else None


def ownership_from(v: str | None) -> str | None:
    if not v:
        return None
    s = js_trim(v).lower()
    if s == "freehold":
        return "Freehold"
    if s == "leasehold":
        return "Leasehold"
    if s.startswith("co-operative") or s.startswith("cooperative"):
        return "Co-operative society"
    if s.startswith("power of attorney"):
        return "Power of attorney"
    return None


_EXTRA_SPLIT = jsre(r",|\+\d+")
_EXTRA_ROOM = jsre(r"(servant|study|pooja|prayer|store|extra)\s*room", True)


def extra_rooms_from(*values: str | None) -> list[str]:
    out: dict[str, None] = {}
    for v in values:
        for part in _EXTRA_SPLIT.split(js_string(v)):
            m = _EXTRA_ROOM.search(part)
            if m:
                w = m.group(1)
                out[f"{w[0].upper()}{w[1:].lower()} room"] = None
    return list(out)


def unit_facts(p: Mapping[str, Any]) -> dict[str, Any]:
    r = _rows(p)

    def get(*headings: str) -> str | None:
        for h in headings:
            v = r.get(h)
            if v:
                return v
        return None

    pn = p.get("projectName")
    society = (js_trim(pn) if isinstance(pn, str) and js_trim(pn) else None) or get("project") or None

    typed_floor = _num(p.get("floorNumber"))
    floor_text = get("floor")
    if typed_floor is not None:
        tf = _num(p.get("totalFloors"))
        floor = {"number": typed_floor, "total": tf}
    elif floor_text:
        floor = floor_from(floor_text, p.get("propertyType"), bool(society))
    else:
        floor = None

    def a(v: Any) -> str | None:
        return v if isinstance(v, str) else None

    furn = p.get("furnishing")
    cov, opn = _num(p.get("coveredParking")), _num(p.get("openParking"))
    dep = _num(p.get("depositInr"))
    t = get("transaction type")
    t = t.lower() if t else None
    own = p.get("ownership")
    if t == "resale" or p.get("listingType") == "resale":
        transaction = "Resale"
    elif t == "new property" or p.get("listingType") == "new_launch":
        transaction = "New"
    else:
        transaction = None
    return {
        "floor": floor,
        "furnishing": furnishing_from(js_string(furn)) or furnishing_from(get("furnished status", "furnishing status")),
        "facing": facing_from(a(p.get("facing"))) or facing_from(get("facing")),
        "carpetAreaSqft": _first_num(_num(p.get("carpetAreaSqft")), lambda: area_sqft_from(get("carpet area", "area carpet area") or "")),
        "superAreaSqft": _first_num(_num(p.get("superAreaSqft")), lambda: area_sqft_from(get("super built-up area", "area saleable area") or "")),
        "builtUpAreaSqft": _first_num(_num(p.get("builtUpAreaSqft")), lambda: area_sqft_from(get("area built-up area") or "")),
        "bathrooms": _first_num(_num(p.get("bathrooms")), lambda: bathrooms_from(get("bath", "bathroom"))),
        "view": view_from(get("view")),
        "age": age_from(get("age of construction")),
        "ownership": ownership_from(own if isinstance(own, str) else get("type of ownership")),
        "parking": {"covered": cov if cov is not None else 0, "open": opn if opn is not None else 0}
        if (cov is not None or opn is not None)
        else parking_from(get("car parking")),
        "deposit": {"inr": dep} if dep is not None else deposit_from(get("deposit amount")),
        "transaction": transaction,
        "extraRooms": extra_rooms_from(get("additional rooms"), get("additional spaces")),
        "society": society,
        "developer": get("developer"),
    }


def _first_num(a: Any, b: Any) -> Any:
    """`a ?? b()`"""
    return a if a is not None else b()


def has_distinguishing_facts(f: Mapping[str, Any]) -> bool:
    return f["floor"] is not None and (f["furnishing"] is not None or f["facing"] is not None)


def floor_label(floor: Mapping[str, Any]) -> str:
    n = floor["number"]
    if n == 0:
        name = "Ground"
    elif n < 0:
        name = "Basement" if n == -1 else f"Basement {-n}"
    else:
        # JS: n % 100 in 11..13 -> "th", else ["th","st","nd","rd"][n % 10] ?? "th"
        d = n % 10
        suffix = "th" if 11 <= n % 100 <= 13 else (["th", "st", "nd", "rd"][int(d)] if float(d).is_integer() and d < 4 else "th")
        name = f"{js_str(n)}{suffix}"
    return f"{name} of {js_str(floor['total'])}" if floor["total"] is not None else name
