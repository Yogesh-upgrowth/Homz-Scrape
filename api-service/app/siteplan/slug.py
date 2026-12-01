"""slugForProperty, extractProjectName, textKey (lib/intelligence/property-view.ts, components/utils/slugify.ts)."""

from __future__ import annotations

from typing import Any, Mapping

from .textutil import WS, is_num, js_str, js_string, js_trim, jsre, text_key  # noqa: F401

_SLUG_STRIP = jsre(r"[^a-z0-9\s-]")
_SLUG_WS = jsre(r"\s+")


def slugify(text: str) -> str:
    t = js_trim(text.lower())
    t = _SLUG_STRIP.sub("", t)
    return _SLUG_WS.sub("-", t)


def id_tail(p: Mapping[str, Any]) -> str:
    """(id||"").split(":").pop()?.slice(-8) || \"\""""
    i = p.get("id") or ""
    last = i.split(":")[-1]
    return last[-8:] if last else ""


def slug_for_property(p: Mapping[str, Any]) -> str:
    return f"{slugify(js_string(p.get('title')) or 'property')}-{id_tail(p)}"


_BAD = {"", "n/a", "na", "null", "undefined", "-", "—", "nil", "none", "tba", "0"}


def clean(v: Any) -> str | None:
    if v is None:
        return None
    s = js_trim(js_str(v))
    if not s:
        return None
    if s.lower() in _BAD:
        return None
    return s


_PROJECT_IN_TITLE = jsre(r"\bin\s+([A-Z][A-Za-z0-9&.' -]{2,40}?),\s*(?:Sector|[A-Z])")
_PROJECT_AT_END = jsre(
    r"\bin\s+(?!Sector\b|Gurgaon\b|Gurugram\b|Sohna\b|New Gurgaon\b)([A-Z][A-Za-z0-9&.' -]{2,60}?)\s*$"
)
_NOT_A_PROJECT = jsre(r"\b(?:road|extension|expressway|highway|marg|city|ncr)\s*$", True)


def extract_project_name(p: Mapping[str, Any]) -> str | None:
    spec_hit = None
    for s in p.get("specifications") or []:
        h = s.get("heading") if isinstance(s, dict) else None
        if isinstance(h, str) and js_trim(h).lower() == "project":
            spec_hit = s
            break
    from_spec = clean(spec_hit.get("value") if spec_hit else None)
    if from_spec:
        return from_spec
    title = p.get("title") or ""
    if not isinstance(title, str):
        title = js_str(title)
    m = _PROJECT_IN_TITLE.search(title)
    if m:
        return clean(m.group(1))
    m2 = _PROJECT_AT_END.search(title)
    if m2 and not _NOT_A_PROJECT.search(m2.group(1)):
        return clean(m2.group(1))
    return None
