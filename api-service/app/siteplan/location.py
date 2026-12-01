r"""Port of the site's lib/listings/listingLocation.ts (sector token, corridor, named locality).

Exactness notes: JS regex semantics are reproduced with re.ASCII (JS \b and /i are ASCII-only
without the `u` flag) and an explicit JS whitespace class for \s; string offsets are UTF-16 code
units like JS (astral characters are split into surrogate pairs before slicing).
"""

from __future__ import annotations

import re
from typing import Any, Mapping, NamedTuple

# JS \s = [\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]
WS = "\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_S = f"[{WS}]"

GURGAON_MAX_SECTOR = 115

_OTHER_TOWNS = re.compile(
    rf"\b(sohna(?!{_S}+road)|manesar|bhiwadi|dharuhera|pataudi|farukh?nagar|noida|faridabad|delhi)\b",
    re.I | re.A,
)
_SECTOR_RE = re.compile(rf"\bsec(?:tor)?[{WS}.\-]*([0-9]{{1,3}}){_S}*([a-d])?\b", re.I | re.A)

_ASTRAL = re.compile("[\U00010000-\U0010ffff]")


def u16(s: str) -> str:
    """Re-express astral characters as surrogate pairs so slice offsets equal JS UTF-16 offsets."""
    if not _ASTRAL.search(s):
        return s

    def pair(m: re.Match) -> str:
        c = ord(m.group(0)) - 0x10000
        return chr(0xD800 + (c >> 10)) + chr(0xDC00 + (c & 0x3FF))

    return _ASTRAL.sub(pair, s)


def js_string(v: Any) -> str:
    """String(v ?? "") for the value kinds a feed row carries."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e21:
        return str(int(v))
    return str(v)


def listing_sector_token(p: Mapping[str, Any]) -> str | None:
    """The listing's Gurgaon sector as a slug-safe token ("65", "82a"), or None."""
    for text in (p.get("location"), p.get("title")):
        blob = u16(js_string(text))
        m = _SECTOR_RE.search(blob)
        if not m:
            continue
        num = int(m.group(1))
        if num < 1 or num > GURGAON_MAX_SECTOR:
            continue
        at = m.start()
        around = blob[max(0, at - 40) : at + len(m.group(0)) + 40]
        if _OTHER_TOWNS.search(around):
            continue
        return f"{num}{(m.group(2) or '').lower()}"
    return None


def sector_label_from_token(token: str) -> str:
    return "Sector " + re.sub(r"([a-d])$", lambda m: m.group(1).upper(), token, flags=re.I)


class CorridorDef(NamedTuple):
    slug: str
    label: str
    match: "re.Pattern[str]"


def _c(p: str) -> "re.Pattern[str]":
    return re.compile(p.replace(r"\s", _S), re.I | re.A)


GURGAON_CORRIDORS = [
    CorridorDef("golf-course-extension-road", "Golf Course Extension Road", _c(r"golf\s*course\s*(extension|ext\.?)\s*road|\bgce\b")),
    CorridorDef("golf-course-road", "Golf Course Road", _c(r"golf\s*course\s*road")),
    CorridorDef("dwarka-expressway", "Dwarka Expressway", _c(r"dwarka\s*express\s*way|dwarka\s*expressway")),
    CorridorDef("sohna-road", "Sohna Road", _c(r"sohna\s*road")),
    CorridorDef("southern-peripheral-road", "Southern Peripheral Road", _c(r"southern\s*peripheral\s*road|\bspr\b")),
    CorridorDef("new-gurgaon", "New Gurgaon", _c(r"new\s*gurgaon|new\s*gurugram")),
    CorridorDef("mg-road", "MG Road", _c(r"\bm\.?\s*g\.?\s*road\b")),
]
_CORRIDOR_BY_SLUG = {c.slug: c for c in GURGAON_CORRIDORS}


def corridor_by_slug(slug: str) -> CorridorDef | None:
    return _CORRIDOR_BY_SLUG.get(slug)


def corridor_place(label: str) -> dict:
    return {
        "isRoad": bool(re.search(r"\b(road|expressway)\b", label, re.I | re.A)),
        "place": label if re.search(r"\bgurgaon\b", label, re.I | re.A) else f"{label}, Gurgaon",
    }


def listing_corridor_slug(p: Mapping[str, Any]) -> str | None:
    blob = u16(f"{js_string(p.get('location'))} {js_string(p.get('title'))}")
    for c in GURGAON_CORRIDORS:
        if c.match.search(blob):
            return c.slug
    return None


class LocalityDef(NamedTuple):
    slug: str
    label: str
    match: "re.Pattern[str]"


_PHASE_WORDS = {1: "1|i|one", 2: "2|ii|two", 3: "3|iii|three", 4: "4|iv|four", 5: "5|v|five"}

GURGAON_LOCALITIES: list[LocalityDef] = [
    LocalityDef(
        f"dlf-phase-{n}",
        f"DLF Phase {n}",
        _c(rf"\bdlf\s*(?:city\s*)?(?:phase|ph\.?)\s*[-\u2013]?\s*(?:{_PHASE_WORDS[n]})\b"),
    )
    for n in (1, 2, 3, 4, 5)
]


def _numbered(base: str, label: str, pattern: str, mx: int) -> list[LocalityDef]:
    return [
        LocalityDef(f"{base}-{k}", f"{label} {k}", _c(rf"\b{pattern}\s*[-\u2013]?\s*(?:{_PHASE_WORDS[k]})\b"))
        for k in range(1, mx + 1)
    ]


GURGAON_LOCALITIES += _numbered("south-city", "South City", r"south\s*city", 2)
GURGAON_LOCALITIES += _numbered("sushant-lok", "Sushant Lok", r"sushant\s*lok(?:\s*phase)?", 3)
GURGAON_LOCALITIES += [
    LocalityDef("nirvana-country", "Nirvana Country", _c(r"\bnirvana\s*country\b")),
    LocalityDef("palam-vihar", "Palam Vihar", _c(r"\bpalam\s*vihar\b")),
    LocalityDef("malibu-towne", "Malibu Towne", _c(r"\bmalibu\s*town(?:e)?\b")),
]
_LOCALITY_BY_SLUG = {l.slug: l for l in GURGAON_LOCALITIES}


def locality_by_slug(slug: str) -> LocalityDef | None:
    return _LOCALITY_BY_SLUG.get(slug)


def listing_locality_slug(p: Mapping[str, Any]) -> str | None:
    for text in (p.get("location"), p.get("title")):
        blob = u16(js_string(text))
        for l in GURGAON_LOCALITIES:
            if l.match.search(blob):
                return l.slug
    return None
