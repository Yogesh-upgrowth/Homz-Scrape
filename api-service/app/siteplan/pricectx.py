"""sectorPriceContext (lib/intelligence/listingContext.ts) for every listing of a segment at once.

Same result per listing as calling the TS function with the whole (sanitized, hidden-dropped)
segment, but grouped: one sorted price list per (sector, commercial, rental) group and per bedroom
count, with the subject's own row taken out by index arithmetic instead of a scan.
"""

from __future__ import annotations

from bisect import bisect_left
from typing import Any, Sequence

from .textutil import is_finite_num, js_round

MIN_SAMPLE = 5


def listing_price(p: dict[str, Any]) -> float | int | None:
    """priceOf() of listingContext.ts / get-listing-record.ts: rental when listingType is rent or rentMonthly != null."""
    rental = is_rental(p)
    v = p.get("rentMonthly") if rental else p.get("priceValue")
    return v if is_finite_num(v) and v > 0 else None


def is_rental(p: dict[str, Any]) -> bool:
    return p.get("listingType") == "rent" or p.get("rentMonthly") is not None


class _Without:
    """A sorted list with one occurrence of `value` removed, indexable without copying."""

    def __init__(self, s: list, value: Any):
        self.s, self.idx, self.n = s, bisect_left(s, value), len(s) - 1

    def __getitem__(self, i: int) -> Any:
        return self.s[i] if i < self.idx else self.s[i + 1]


def _median_of(seq: Any, n: int) -> float | int:
    mid = n // 2
    if n % 2:
        return seq[mid]
    return js_round((seq[mid - 1] + seq[mid]) / 2)


def price_contexts(rows: Sequence[dict[str, Any]], sectors: Sequence[str | None]) -> list[dict[str, Any] | None]:
    groups: dict[tuple, dict[str, Any]] = {}
    for i, p in enumerate(rows):
        sec = sectors[i]
        if not sec:
            continue
        price = listing_price(p)
        if price is None:
            continue
        g = groups.setdefault((sec, bool(p.get("isCommercial")), is_rental(p)), {"all": [], "beds": {}})
        g["all"].append(price)
        b = p.get("bedrooms")
        if b is not None:
            g["beds"].setdefault(b, []).append(price)
    for g in groups.values():
        g["all"].sort()
        for v in g["beds"].values():
            v.sort()

    out: list[dict[str, Any] | None] = []
    for i, p in enumerate(rows):
        sec = sectors[i]
        price = listing_price(p)
        if not sec or price is None:
            out.append(None)
            continue
        g = groups[(sec, bool(p.get("isCommercial")), is_rental(p))]
        pool = _Without(g["all"], price)
        matched = False
        b = p.get("bedrooms")
        if b is not None:
            same = g["beds"].get(b)
            if same is not None and len(same) - 1 >= MIN_SAMPLE:
                pool = _Without(same, price)
                matched = True
        if pool.n < MIN_SAMPLE:
            out.append(None)
            continue
        med = _median_of(pool, pool.n)
        if med is None or med <= 0:
            out.append(None)
            continue
        out.append({
            "sector": sec,
            "medianInr": med,
            "deltaPct": js_round(((price - med) / med) * 1000) / 10,
            "sampleSize": pool.n,
            "bedroomMatched": matched,
        })
    return out
