"""The compound indexes the API needs (spec section 5), validated against real field names.

Deviations from the spec text, forced by reality (see DECISIONS_NEEDED.md):
  * the spec wrote `segment`; in this warehouse `segment` is a *price band*
    (affordable/mid/premium...). The category lives in `listing_type`.
  * every list query adds `display_rank > 0` (published + canonical), so the rank
    sort key is also a range filter on the last key: one index serves filter+sort.
  * projects need a stored `feed_kind` (residential|commercial) because the
    exporter classifies by regex over name/description/configurations, which Mongo
    cannot do in an index.

Every index ends with `_id` because list queries sort on (key, _id): the `_id`
tie-break keeps pagination stable, and without it in the index Mongo falls back to a
blocking in-memory SORT (measured on the local replica, see BENCHMARKS.md).

Each entry: (collection, name, key spec, purpose)
"""

from __future__ import annotations

PREFIX = [("city", 1), ("listing_type", 1), ("is_active", 1)]
PROJECT_PREFIX = [("city", 1), ("feed_kind", 1), ("is_active", 1)]

INDEXES: list[tuple[str, str, list[tuple[str, int]], str]] = [
    ("properties", "ix_api_rank", PREFIX + [("display_rank", -1), ("_id", 1)], "default list order, sitemap paging"),
    ("properties", "ix_api_type_rank", PREFIX + [("property_type", 1), ("display_rank", -1), ("_id", 1)], "type filter; facet counts"),
    ("properties", "ix_api_beds_rank", PREFIX + [("bedrooms", 1), ("display_rank", -1), ("_id", 1)], "bedrooms filter; facet counts"),
    ("properties", "ix_api_sector_rank", PREFIX + [("sector", 1), ("display_rank", -1), ("_id", 1)], "sector filter; sector stats"),
    ("properties", "ix_api_price", PREFIX + [("price", 1), ("_id", 1)], "price filter/sort (sale, commercial, pg)"),
    ("properties", "ix_api_rent", PREFIX + [("rent_monthly", 1), ("_id", 1)], "rent filter/sort"),
    ("properties", "ix_api_feedpos", PREFIX + [("feed_pos", 1), ("_id", 1)], "/export order = feed position snapshot (rows without one follow, by _id)"),
    ("properties", "ix_api_newest", PREFIX + [("scraped_at", -1), ("_id", 1)], "sort=newest"),
    # --- site plan fields (scripts/backfill_site_plan.py): one-record and one-page lookups, never a segment ---
    ("properties", "ix_api_site_slug", PREFIX + [("site.slug", 1), ("site.pos", 1)], "unit page: slug -> first record in segment order"),
    ("properties", "ix_api_site_tail", PREFIX + [("site.tail", 1), ("site.pos", 1)], "moved-slug redirect by id tail"),
    ("properties", "ix_api_site_pos", PREFIX + [("site.pos", 1)], "by-ids, segment-order reads"),
    ("properties", "ix_api_site_spos", PREFIX + [("site.spos", 1)], "unfiltered pagination (range on the site's sorted position)"),
    ("properties", "ix_api_site_sector_pos", PREFIX + [("site.sector", 1), ("site.pos", 1)], "sector slice, segment order"),
    ("properties", "ix_api_site_sector_spos", PREFIX + [("site.sector", 1), ("site.spos", 1)], "sector slice, sorted order (hubs)"),
    ("properties", "ix_api_site_society_pos", PREFIX + [("site.society", 1), ("site.pos", 1)], "society slice (comparisons, project market)"),
    ("properties", "ix_api_site_corridor_spos", PREFIX + [("site.corridor", 1), ("site.spos", 1)], "corridor hub slice, sorted order"),
    ("properties", "ix_api_site_locality_spos", PREFIX + [("site.locality", 1), ("site.spos", 1)], "locality hub slice, sorted order"),
    ("properties", "ix_api_site_socslug_spos", PREFIX + [("site.society_slug", 1), ("site.spos", 1)], "project page: listings filed under a project (slugified project name), sorted order"),
    ("properties", "ix_api_site_sitemap", PREFIX + [("site.in_sitemap", 1), ("site.pos", 1)], "sitemap unit ids"),
    # --- filtered listing view (site.f, scripts/backfill_site_plan.py): one filter narrows by index, the rest is checked on the keys
    ("properties", "ix_api_site_f_type", PREFIX + [("site.f.t", 1), ("site.spos", 1)], "filtered list: property type, sorted order"),
    ("properties", "ix_api_site_f_beds", PREFIX + [("site.f.b", 1), ("site.spos", 1)], "filtered list: bedrooms (exact, N+), sorted order"),
    ("properties", "ix_api_site_f_status", PREFIX + [("site.f.s", 1), ("site.spos", 1)], "filtered list: possession, sorted order"),
    ("properties", "ix_api_site_f_ltype", PREFIX + [("site.f.l", 1), ("site.spos", 1)], "filtered list: sale type, sorted order"),
    ("properties", "ix_api_site_f_val", PREFIX + [("site.spos", 1), ("site.f.v", 1)], "filtered list: budget band, checked on the index keys in sorted order"),
    ("properties", "ix_api_site_f_furn", PREFIX + [("site.f.u", 1), ("site.spos", 1)], "filtered list: furnishing, sorted order"),
    ("properties", "ix_api_site_f_text", PREFIX + [("site.spos", 1), ("site.f.qt", 1), ("site.f.ql", 1), ("site.f.g", 1)], "filtered list: free text q and golf, checked on the index keys without fetching documents"),
    # --- stored project catalogue (scripts/backfill_site_catalogue.py): single lookups and ordered pages ---
    ("site_projects", "ix_site_projects_ord", [("city", 1), ("ord", 1)], "catalogue pages in catalogue order"),
    ("site_projects", "ix_site_projects_slug", [("city", 1), ("slug", 1)], "matchProject prefix lookups"),
    ("site_projects", "ix_site_projects_sector", [("city", 1), ("sector_slug", 1), ("ord", 1)], "one sector's projects, catalogue order"),
    ("projects", "ix_api_scraped", [("scraped_at", -1)], "fixes the failing export sort (error 292)"),
    ("projects", "ix_api_prj_rank", PROJECT_PREFIX + [("display_rank", -1), ("_id", 1)], "default list order, sitemap"),
    ("projects", "ix_api_prj_status", PROJECT_PREFIX + [("status", 1), ("display_rank", -1), ("_id", 1)], "status filter"),
    ("projects", "ix_api_prj_sector", PROJECT_PREFIX + [("sector", 1), ("display_rank", -1), ("_id", 1)], "sector filter"),
    ("projects", "ix_api_prj_feedpos", PROJECT_PREFIX + [("feed_pos", 1), ("_id", 1)], "/export order = feed position snapshot"),
    ("projects", "ix_api_prj_newest", PROJECT_PREFIX + [("scraped_at", -1), ("_id", 1)], "sort=newest"),
]
