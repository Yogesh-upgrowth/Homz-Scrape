"""build_site_plan(): everything the site derives from a whole properties segment, as one pure function.

    build_site_plan(feed_rows_in_segment_order, category, now) -> {listing id: site subdocument}

`feed_rows_in_segment_order` are the feed-shaped rows (what /export returns, in /export order). The
function applies the site's read boundary exactly as lib/listings/segmentCache.ts and app/sitemap.ts do
(sanitizeSegment, HIDDEN_LISTING_IDS dropped for pages; the sitemap keeps hidden rows and drops rows
without a title) and returns the stored `site` subdocument per id (see README "site plan fields").
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence

from ..rank import commercial_group_index, group_index
from .filterkeys import filter_keys
from .location import listing_sector_token
from .plan import build_index_plan
from .pricectx import price_contexts
from .review import review_indexable
from .sanitize import is_project_record, sanitize_listing
from .similar import similar_ids
from .slug import extract_project_name, id_tail, slug_for_property, slugify
from .textutil import text_key
from .unitfacts import unit_facts

SITE_PLAN_VERSION = 1
HIDDEN_LISTING_IDS = frozenset({"squareyards:10581254"})  # lib/listings/segmentCache.ts


def ms_of(now: datetime) -> int:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return int(now.timestamp() * 1000)


def build_site_plan(rows: Sequence[dict[str, Any]], category: str, now: datetime) -> dict[str, dict[str, Any]]:
    now_ms, year = ms_of(now), now.astimezone(timezone.utc).year
    sanitized_all = [sanitize_listing(r) for r in rows]
    page_rows = [r for r in sanitized_all if (r.get("id") or "") not in HIDDEN_LISTING_IDS]

    facts_cache: dict[int, Any] = {}
    page_plan = build_index_plan(page_rows, category, now_ms, year, facts_cache)

    # the sitemap builds its plan from rows with a title, hidden ids included
    sm_rows = [r for r in sanitized_all if r.get("title")]
    same_inputs = len(sm_rows) == len(page_rows) and all(a is b for a, b in zip(sm_rows, page_rows))
    sm_plan = page_plan if same_inputs else build_index_plan(sm_rows, category, now_ms, year)

    sectors = [listing_sector_token(p) for p in page_rows]
    ctx = price_contexts(page_rows, sectors)
    sim = similar_ids(page_rows, sectors, page_plan)
    group_of = commercial_group_index if category == "Commercial" else group_index  # the site's extra complete-first sort
    order = sorted(range(len(page_rows)), key=lambda i: (group_of(page_rows[i]), i))
    spos = [0] * len(page_rows)
    for rank, i in enumerate(order):
        spos[i] = rank

    out: dict[str, dict[str, Any]] = {}
    for i, p in enumerate(page_rows):
        pid = p.get("id")
        if not pid:
            continue
        d = page_plan[pid]
        site: dict[str, Any] = {
            "v": SITE_PLAN_VERSION,
            "hidden": False,
            "pos": i,
            "spos": spos[i],
            "slug": slug_for_property(p),
            "tail": id_tail(p),
            "sector": sectors[i],
            "society": text_key(extract_project_name(p)),
            "indexable": d["indexable"],
            "reasons": d["reasons"],
            "canonical_slug": d["canonicalSlug"],
        }
        name = extract_project_name(p)
        soc_slug = slugify(name) if name else ""
        if len(soc_slug) >= 4:  # listingsByProject skips shorter keys
            site["society_slug"] = soc_slug
        if d.get("postingIds"):
            site["posting_ids"] = d["postingIds"]
        facts = facts_cache.get(id(p))
        if facts is None:
            facts = facts_cache[id(p)] = unit_facts(p)
        site["f"] = filter_keys(p, facts.get("furnishing"))  # what filterProperties reads (site/filterkeys.py)
        site["project_record"] = is_project_record(p)
        site["price_ctx"] = ctx[i]
        site["similar"] = sim[i]
        out[pid] = site

    for r in sm_rows:
        pid = r.get("id")
        if not pid:
            continue
        member = (not is_project_record(r)) and review_indexable(r, year) and bool((sm_plan.get(pid) or {}).get("indexable"))
        if pid in out:
            out[pid]["in_sitemap"] = member
        elif pid in HIDDEN_LISTING_IDS:
            out[pid] = {"v": SITE_PLAN_VERSION, "hidden": True, "slug": slug_for_property(r), "in_sitemap": member}
    for pid, s in out.items():
        s.setdefault("in_sitemap", False)
    return out
