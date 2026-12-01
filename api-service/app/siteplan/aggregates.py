"""Whole-segment aggregates the site computes at request time, precomputed (post-scrape step).

`build_aggregates(rows, plan, category, deps, hidden_ids)` is pure and shared by the parity gate
(scripts/check_aggregate_parity.py) and the backfill script (scripts/backfill_site_aggregates.py).

Inputs
  rows        every row of the segment AFTER the site's sanitizeSegment(), in segment (feed) order,
              hidden ids and untitled rows still present (the sitemap and the pages filter them
              differently, exactly as in the site).
  plan        the index plan the SITEMAP reads: id -> decision with `canonicalSlug` (dict) or
              `.canonical_slug` (object). The sitemap builds it from title-filtered rows that still
              contain hidden ids (app/sitemap.ts fetchPropertyEntries).
  deps        Deps(furnishing_of, review_ok, slug_of): the unitFacts().furnishing, reviewListing()
              .indexable and slugForProperty() ports (fork A's siteplan modules, or oracle values).
  hidden_ids  segmentCache HIDDEN_LISTING_IDS.

Output (one dict per aggregate; the backfill stores each as a doc in `site_aggregates`
with _id "properties:<category>:<name>"):
  facets, meta, sector_counts, corridor_counts, locality_counts, location_hubs, sitemap, city_cuts, city_market
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from . import facets as F
from . import filters as FL
from . import hubcuts as HC
from . import citymarket as CM

HIDDEN_LISTING_IDS = frozenset(["squareyards:10581254"])


@dataclass
class Deps:
    furnishing_of: Callable[[dict], Any]
    review_ok: Callable[[dict], bool]
    slug_of: Callable[[dict], str]
    society_of: Callable[[dict], Any] | None = None  # extractProjectName
    floor_number_of: Callable[[dict], Any] | None = None  # unitFacts().floor?.number


_DATE_RE = re.compile(
    r"^(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d)(?:\.(\d+))?)?\s*(Z|[+-]\d\d:?\d\d)?)?$"
)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def parse_js_date_ms(v: Any) -> int | None:
    """new Date(v).getTime() for the ISO-8601 shapes the feed carries; None otherwise.
    Fractions beyond milliseconds are truncated (V8); a missing offset is read as UTC (Vercel runs
    in UTC)."""
    if not isinstance(v, str) or not v:
        return None
    m = _DATE_RE.match(v.strip())
    if not m:
        return None
    y, mo, d, hh, mi, ss, frac, tz = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0), tzinfo=timezone.utc)
    except ValueError:
        return None
    ms = int(((frac or "") + "000")[:3])
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        dt -= sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return int((dt - _EPOCH).total_seconds()) * 1000 + ms


def iso_ms(ms: int | None) -> str | None:
    if ms is None:
        return None
    dt = _EPOCH + timedelta(milliseconds=ms)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def max_date_iso(values: list) -> str | None:
    ms = [m for m in (parse_js_date_ms(v) for v in values) if m is not None]
    return iso_ms(max(ms)) if ms else None


def _canonical(plan: Mapping[str, Any], pid: str | None) -> str | None:
    if not pid:
        return None
    d = plan.get(pid)
    if d is None:
        return None
    if isinstance(d, Mapping):
        return d.get("canonicalSlug")
    return getattr(d, "canonical_slug", None)


def _counts(fn: Callable[[dict], Any], rows: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for p in rows:
        k = fn(p)
        if k:
            out[k] = out.get(k, 0) + 1
    return out


def build_aggregates(
    rows: list[dict],
    plan: Mapping[str, Any],
    category: str,
    deps: Deps,
    hidden_ids: frozenset = HIDDEN_LISTING_IDS,
) -> dict[str, Any]:
    ctx = FL.Ctx(deps.furnishing_of)
    hidden = lambda p: (p.get("id") or "") in hidden_ids  # noqa: E731

    # what getSegment() hands to pages
    page_rows = [p for p in rows if not hidden(p)]
    sorted_rows = FL.sorted_segment(page_rows)

    # what app/sitemap.ts fetchPropertyEntries() builds
    corrected = [p for p in rows if p.get("title")]
    properties = [p for p in corrected if deps.review_ok(p)]
    all_rows = [p for p in corrected if not hidden(p)]

    def unit_key(p: dict) -> str:
        c = _canonical(plan, p.get("id"))
        return c if c is not None else deps.slug_of(p)

    has_hub_routes = category in ("Sale", "Rent")
    hubs_loc = F.build_location_hubs(properties, category, ctx) if has_hub_routes else []
    hubs_bhk = F.build_sector_bhk_hubs(properties, category, ctx) if has_hub_routes else []
    hubs_floor = F.build_locality_floor_hubs(properties, category, ctx) if has_hub_routes else []
    location_hubs = [h["facet"] for h in hubs_loc + hubs_bhk + hubs_floor]

    sitemap_facets = []
    for facet in F.static_facets_for(category) + location_hubs:
        filtered = FL.filter_properties(properties, facet["filters"], category, ctx)
        if not filtered:
            continue
        seen: set[str] = set()
        pageable = []
        for p in FL.filter_properties(all_rows, facet["filters"], category, ctx):
            k = unit_key(p)
            if k in seen:
                continue
            seen.add(k)
            pageable.append(p)
        pages = min(F.SITEMAP_MAX_PAGE, max(1, -(-len(pageable) // F.LISTING_PAGE_SIZE)))
        sitemap_facets.append(
            {
                "slug": facet["slug"],
                "location": bool(facet.get("location")),
                "pages": pages,
                "lastmod": max_date_iso([p.get("updatedAt") for p in pageable]),
            }
        )

    def hub_list(hubs: list[dict]) -> list[dict]:
        return [{"slug": h["facet"]["slug"], "count": h["count"]} for h in hubs]

    return {
        "facets": FL.compute_facets(sorted_rows),
        "meta": {
            "total": len(sorted_rows),
            "newest_updated_at": max_date_iso([p.get("updatedAt") for p in sorted_rows]),
        },
        "sector_counts": _counts(ctx.sector, page_rows),
        "corridor_counts": _counts(ctx.corridor, page_rows),
        "locality_counts": _counts(ctx.locality, page_rows),
        "location_hubs": hub_list(F.build_location_hubs(page_rows, category, ctx)) if has_hub_routes else [],
        "city_cuts": HC.city_cuts(sorted_rows, category, deps.society_of, deps.floor_number_of)
        if deps.society_of and deps.floor_number_of
        else None,
        "city_market": CM.build_city_market(sorted_rows, category) if has_hub_routes else None,
        "sitemap": {
            "index_lastmod": max_date_iso([p.get("updatedAt") for p in properties]),
            "facets": sitemap_facets,
            "hubs": {"location": hub_list(hubs_loc), "sector_bhk": hub_list(hubs_bhk), "locality_floor": hub_list(hubs_floor)},
            "reviewable": len(properties),
        },
    }
