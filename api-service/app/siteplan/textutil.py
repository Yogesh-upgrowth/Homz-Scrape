"""JS-semantics helpers shared by the site-plan ports.

Python's `re` and number/string behaviour differ from JavaScript in ways that matter for an exact
port: \s and `$`, ignore-case folding, Math.round, trim(), parseFloat/parseInt, String(number) and
Date parsing. Everything here reproduces the JS behaviour the site's code relies on.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

# JS \s = [\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]
WS = "\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
WS_CHARS = "".join(ch for ch in "\t\n\v\f\r \u00a0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff") + "".join(
    chr(c) for c in range(0x2000, 0x200B)
)


def jsre(src: str, ignorecase: bool = False, multiline: bool = False) -> "re.Pattern[str]":
    """Compile a JS-flavoured pattern: \s -> JS whitespace, `$` -> end of string, ASCII \w \d \b.

    `src` is written in JS syntax (non-unicode mode). Supported translation: \s, \S (outside
    classes), and an unescaped `$` outside a class.
    """
    out: list[str] = []
    i, n, in_class = 0, len(src), False
    while i < n:
        c = src[i]
        if c == "\\" and i + 1 < n:
            nxt = src[i + 1]
            if nxt == "s":
                out.append(WS if in_class else f"[{WS}]")
            elif nxt == "S" and not in_class:
                out.append(f"[^{WS}]")
            else:
                out.append(c + nxt)
            i += 2
            continue
        if c == "[" and not in_class:
            in_class = True
        elif c == "]" and in_class:
            in_class = False
        if c == "$" and not in_class:
            out.append(r"\Z")
        else:
            out.append(c)
        i += 1
    flags = re.A
    if ignorecase:
        flags |= re.I
    if multiline:
        flags |= re.M
    return re.compile("".join(out), flags)


_RE_WS = re.compile(f"[{WS}]+")
_RE_WS2 = re.compile(f"[{WS}]{{2,}}")


def js_trim(s: str) -> str:
    return s.strip(WS_CHARS)


def collapse_ws(s: str) -> str:
    """s.replace(/\s+/g, " ")"""
    return _RE_WS.sub(" ", s)


def collapse_ws2(s: str) -> str:
    """s.replace(/\s{2,}/g, " ")"""
    return _RE_WS2.sub(" ", s)


def js_string(v: Any) -> str:
    """String(v ?? "") for the value kinds a feed row carries."""
    if v is None:
        return ""
    return js_str(v)


def js_str(v: Any) -> str:
    """String(v) for strings, numbers and booleans."""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v:
            return "NaN"
        if v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        r = repr(v)
        if "e" in r:  # JS prints 1e+21, 1e-7
            m, e = r.split("e")
            sign = "-" if e.startswith("-") else "+"
            return f"{m}e{sign}{e.lstrip('+-').lstrip('0') or '0'}"
        return r
    if v is None:
        return "null"
    return str(v)


def is_num(v: Any) -> bool:
    """typeof v === "number" (JSON numbers; excludes bool)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_finite_num(v: Any) -> bool:
    return is_num(v) and not (isinstance(v, float) and (math.isnan(v) or math.isinf(v)))


def js_round(x: float) -> int:
    """Math.round: halves round toward +Infinity."""
    f = math.floor(x)
    return int(f + 1) if x - f >= 0.5 else int(f)


_PF = re.compile(r"[+-]?(?:Infinity|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)", re.A)


def js_parse_float(s: str) -> float:
    s = s.lstrip(WS_CHARS)
    m = _PF.match(s)
    if not m:
        return float("nan")
    return float(m.group(0).replace("Infinity", "inf"))


_PI = re.compile(r"[+-]?\d+", re.A)


def js_parse_int(s: str) -> float:
    """parseInt(s, 10): int or NaN."""
    s = s.lstrip(WS_CHARS)
    m = _PI.match(s)
    return int(m.group(0)) if m else float("nan")


_ISO = re.compile(
    r"^([+-]\d{6}|\d{4})(?:-(\d{2})(?:-(\d{2}))?)?"
    r"(?:T(\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?(Z|[+-]\d{2}:\d{2})?)?$"
)


def parse_date_ms(v: Any) -> int | None:
    """dateOf(v): `new Date(v)` for ISO-8601 strings, epoch ms, or None when invalid.

    Date-only forms are UTC and date-time without an offset is read as UTC (the oracle runs with
    TZ=UTC, and the scraper writes UTC). Other (non-ISO) formats are treated as invalid: none exist
    in the feed (checked), and the parity run would show it.
    """
    if not isinstance(v, str) or not v:
        return None
    m = _ISO.match(v)
    if not m:
        return None
    y, mo, d, hh, mi, ss, frac, tz = m.groups()
    try:
        y_i = int(y)
        mo_i = int(mo) if mo else 1
        d_i = int(d) if d else 1
        h_i = int(hh) if hh else 0
        mi_i = int(mi) if mi else 0
        s_i = int(ss) if ss else 0
        if not (1 <= mo_i <= 12 and 1 <= d_i <= 31 and h_i <= 24 and mi_i <= 59 and s_i <= 59):
            return None
        ms = int(((frac or "") + "000")[:3]) if frac else 0
        if h_i == 24 and (mi_i or s_i or ms):
            return None
        dt = datetime(y_i, mo_i, d_i, 0, 0, 0, tzinfo=timezone.utc)  # raises on e.g. Feb 30
    except (ValueError, OverflowError):
        return None
    total = int(dt.timestamp()) * 1000 + (h_i * 3600 + mi_i * 60 + s_i) * 1000 + ms
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        total -= sign * (int(tz[1:3]) * 60 + int(tz[4:6])) * 60_000
    return total


def text_key(v: Any) -> str | None:
    """textKey(): trim, lower-case, collapse whitespace; None when empty."""
    t = collapse_ws(js_trim(js_string(v)).lower())
    return t or None
