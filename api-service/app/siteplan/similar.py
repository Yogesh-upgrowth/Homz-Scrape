"""Candidate ids of similarListings() (lib/intelligence/get-listing-record.ts), first 12, in the TS order.

Same sector, same bedroom count (null == null), asking price within +-20% (closest first, ties by
segment order), excluding project records and second postings (plan canonicalSlug). The site
resolves views, de-duplicates by href and keeps 6 from these 12 records itself.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import Any, Mapping, Sequence

from .pricectx import listing_price
from .sanitize import is_project_record

HEADROOM = 12


def similar_ids(rows: Sequence[dict[str, Any]], sectors: Sequence[str | None],
                plan: Mapping[str, Mapping[str, Any]]) -> list[list[str]]:
    prices = [listing_price(p) for p in rows]
    groups: dict[tuple, list[tuple[float, int]]] = {}
    for i, p in enumerate(rows):
        tok = sectors[i]
        if not tok or prices[i] is None:
            continue
        if is_project_record(p):
            continue
        pid = p.get("id")
        if pid and (plan.get(pid) or {}).get("canonicalSlug"):
            continue
        b = p.get("bedrooms")
        groups.setdefault((tok, b), []).append((prices[i], i))
    for g in groups.values():
        g.sort()
    keys = {k: [x[0] for x in g] for k, g in groups.items()}

    out: list[list[str]] = []
    for i, p in enumerate(rows):
        tok, price = sectors[i], prices[i]
        if not tok or price is None:
            out.append([])
            continue
        b = p.get("bedrooms")
        g = groups.get((tok, b))
        if not g:
            out.append([])
            continue
        ks = keys[(tok, b)]
        lo = bisect_left(ks, price * 0.8 - max(1.0, price * 1e-6))
        hi = bisect_right(ks, price * 1.2 + max(1.0, price * 1e-6))
        cands: list[tuple[float, int]] = []
        for pp, j in g[lo:hi]:
            if rows[j].get("id") == p.get("id"):
                continue
            if abs(pp - price) / price > 0.2:
                continue
            cands.append((abs(pp - price), j))
        cands.sort()
        out.append([rows[j]["id"] for _, j in cands[:HEADROOM]])
    return out
