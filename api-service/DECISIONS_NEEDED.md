# Decisions for the owner

Each item: what, options, the **default I implemented** (so nothing is blocked). Reverse any by telling me.

## 1. Atlas credentials failed: all real-data checks used a local mongod
- What: `HOMZ_MONGODB_URI` in `Homz-Scrape/.env` (dated Sep 29) returns `bad auth : authentication failed` (Mongo error 8000). Almost certainly the password was already rotated (or the user removed). One connection attempt with 3 retries was made per tool run; no further hammering.
- Default: recorded here, continued without Atlas. Real-field validation used the scraper's write path (`db/repository.py`) plus a local `mongod 8.2.1` loaded from the Dec-1 feed export. The opt-in Atlas tests (`RUN_ATLAS_TESTS=1`) skip with a masked message until a working read-only URI is supplied; they are ready to run.
- Consequence: **no query was ever explained or timed on Atlas**; index choices were validated locally only (see BENCHMARKS.md, STATUS.md).

## 2. Spec says `segment`, reality is `listing_type`
- `segment` in this warehouse is a price band (affordable/mid/premium/luxury). The category is `listing_type` (sale/resale/new_launch/project => Sale; rent; pg; commercial). All indexes and queries use `listing_type`.

## 3. `display_rank` design and in-group order (DECIDED: option (b), implemented)
- Rank = `group * 10^10 + tiebreak`, `group` = the six (demotion tier, has-RERA) groups the site's three stable sorts amount to; **0 = not served** (duplicates with `canonical_id`, unpublishable rows per the exporter's `is_publishable`, unknown type).
- Inside a group the site's order is the exporter's Mongo natural order (not reproducible from the document alone). **Decision (owner): at backfill time snapshot the current feed position** (`data/feed/<city><Category>.json`, same files and `results[i].id` key the exporter writes) and store it as `feed_pos`. Rows with `feed_pos` rank by it (earlier first). Rows without one (scraped after the backfill) rank **after all snapshotted rows of their group, newest `first_seen_at` first** (undated last). Constants: `SNAPSHOT_BASE = 5e9` splits the tiebreak range of a group.
- Run it once: `HOMZ_ALLOW_WRITES=1 python scripts/backfill_display_rank.py --feed-snapshot --apply` (owner only; dry run first). A stored `feed_pos` is never replaced by a later run; the post-scrape mode (`--since-hours`, no flag) only ranks new/changed rows. The snapshot must come from the feed the site serves at cut-over.
- Proven: `scripts/check_rank_parity.py` runs the site's real `sortDemotedLast(sortByReraFirst(sortByImageFirst(...)))` through node and the real backfill code path (`compute_updates` + snapshot), ordered as the API orders (`display_rank desc, _id`): **identical row for row** on Sale 25,116, Rent 15,121, Commercial 572. It also checks the new-row rule on a simulated 5% tail of un-snapshotted rows.
- Consequence to know: after cut-over new rows sit at the END of their group, so on the first pages the newest listings only appear once the group above them is exhausted (the site shows them in feed position today, which for new rows is also the end of the natural order). If you later want freshness first, change `tiebreak_new` or rerun the snapshot with a different source.
- Projects use a simpler rule (own-image first, then oldest first seen); the site has no single global project order to match.

## 4. API refuses to list until the backfill has run
- List/sitemap endpoints need `display_rank` (and `feed_kind` on projects). Until it exists they return `503 RANK_NOT_READY` rather than sorting 25k documents in memory. Detail, facets and sector stats work without it. `API_RANK_FALLBACK=1` computes order in Python over a capped (6,000) candidate set and flags it with `X-Homz-Rank-Source: computed-fallback`; it is for tests/migration only.

## 5. Projects need two stored fields
- `feed_kind` (residential|commercial): the exporter classifies projects by regex over name/description/configurations, which Mongo cannot index. It is written by the same backfill as `display_rank`. Detail endpoints classify in Python so they work without it.
- Project rows from the API carry an extra `id` (`squareyards:<id>`); the legacy project feed row has none. Purely additive; a by-id API needs it.

## 6. Delisted/missing => 404 (your decision), and what changes for the site
- The old feed kept removed listings for 30 days with `removedAt` set so the site could retire the page. The API serves only `is_active: true`; anything else is `404 NOT_FOUND` with the standard envelope (cached 60 s). The site's "retire the page" branch will not receive `removedAt` rows any more; confirm that is intended when the site phase starts.

## 7. Query normalisation = 308 redirect, unknown params = 400
- A CDN cache key is the URL, and a function cannot rewrite it, so non-canonical spellings (`?limit=20&page=1&type=Apartment`) are redirected (308, cached) to the canonical one. Unknown parameter names are `400` (not ignored), so random query strings cannot fan out into unlimited cache entries. The site must build canonical URLs (`app/params.py:canonical_query` is the reference).

## 8. Sector / locality filters need a data check
- `sector=82a` is normalised to the stored form `Sector 82A` (what `db/repository.py` writes from `location.sector`, e.g. "Sector 82"). `locality` is a case-insensitive exact regex (not index-supported, but always narrowed by the city+type index prefix). **VERIFY on real documents** once a working URI exists: the exact stored `sector` strings (and `sector` can be null for projects without a sector).

## 9. Vendoring instead of refactoring the scraper
- The Vercel root is `api-service/`, so it cannot import `../src/homz`. Rather than touch scraper code, `scripts/sync_vendor.py` copies nine pure modules into `app/vendor/` with only import paths rewritten, and a test fails if they drift. No scraper file was modified. Small shims replace `homz.settings` / blobstore / geo.

## 10. Placeholder image and published cities must match the exporter
- The Dec-1 feed has **no** placeholder image (3,308 Sale / 2,660 Rent rows have `images: []`), although the scraper `.env` defines `HOMZ_PLACEHOLDER_PATH`. To return exactly the feed row, leave `HOMZ_PLACEHOLDER_PATH` **unset** on `homz-api`. If you want the "Images coming soon" placeholder served, set it; the site's `COMING_SOON_IMAGE_HASH` ordering logic already expects it. (The rank code treats both consistently.)
- `HOMZ_PUBLISHED_CITIES=gurgaon` / `HOMZ_FEED_CITIES=ggn` mirror the exporter default; widen both together.

## 11. Driver: PyMongo async instead of Motor
- Uses `pymongo.AsyncMongoClient` (PyMongo >= 4.13). Motor is the legacy wrapper that MongoDB has deprecated in favour of PyMongo's native async API (from memory of the MongoDB announcement; I did not re-verify the dates). Same capabilities, one less dependency.

## 12. Heavier endpoints and counts
- `pagination.total` costs one extra `count_documents` per list request (~7 ms locally). Facets/sector stats/sitemap scan more (facets ~160 ms p50 locally, spikes ~880 ms) and are fine only because of the 1-day CDN cache. If Flex ops/sec becomes a problem, first drop `total` for deep pages, then precompute facets in the post-scrape step.

## 13. Sitemap category naming
- `/v1/sitemap/{category}` accepts `sale|rent|commercial|pg` (properties) and `project-residential|project-commercial` because `commercial` alone is ambiguous between properties and projects.

## 14. Index set (12) and storage
- 7 on `properties` (about 8 MB total with `projects` on the local replica), 5 on `projects`. All end in `_id` (stable pagination and no in-memory SORT; measured). Existing 25 indexes are untouched; consider dropping unused ones later (`$indexStats`). Creating them on Atlas is a write: owner approval needed (see NEEDS_FROM_OWNER.md).

## 15. The project catalogue is computed by the site's own TypeScript (decision needed: where that step runs)
The catalogue (normalise, de-duplicate, HARERA, owner overrides, overview cleaning) lives in the site repo and changes with its content
files. A Python port would be thousands of lines plus a copy of those content files that drifts. Instead `scripts/build-derived-aggregates.mjs`
(site repo) runs the site's real functions and `scripts/backfill_site_catalogue.py` stores the result (`site_projects`, one JSON-text
document per project, plus aliases and small aggregates). Parity is exact by construction; the API serves it unchanged (checked 7,800+
comparisons). Consequence: the post-scrape workflow needs node and a checkout of the site repo (or a scheduled Action in the site repo that
calls the loader). Alternative: port to Python (large, drifts). Default: the node step.

## 16. Clock-dependent derived decisions
`site.indexable`/`reasons` (freshness windows), the catalogue (HARERA registrations without a record use `new Date()`) and
`developer:dlf:rentals.fresh` are evaluated when the step runs and stay frozen until the next run; the old site re-evaluated them on every
regeneration. With a weekly scrape they could be up to a week old. Default: run the derived steps daily and purge with `--derived`.
Alternative: move the clock-dependent part to render time (more code on the site, exact parity harder).

## 17. Filtered view semantics
`/site-filter` reproduces `filterProperties` exactly (256 filter sets over four segments: ids and order identical). Differences by design: an unknown
query key, a malformed token (for example `type=a b`) or `q` longer than 80 characters is a 400; the site treats the first two as "matches
nothing". The site client maps a 400 to an empty result. `q` and `golf` are substring scans over stored lower-cased title/location/golf
keys (index-key scans, bounded by `maxTimeMS`); there is no text index because that would change substring semantics.

## 18. Static facet hubs still read their whole facet
`/buy-property/gurgaon/3-bhk` and the other static facets read every row their one fixed filter keeps, as pages of 100 from `/site-filter`
(2 at a time). That is a fraction of a segment, not one record. A per-facet stored page model (counts, deduped first pages, hub intelligence
inputs) would make them cheap; not built. Decide whether the preview numbers justify it.

## 19. Per-key site-plan writes
`backfill_site_plan.py` now writes only plan-owned keys of `site` (it used to replace the whole subdocument and wiped `site.corridor`,
`site.locality` and `site.comparison` written by the aggregates step). Re-runs are idempotent. No decision needed; recorded because it
changes what the step writes (dot-path `$set`/`$unset` per key).

## 20. Data repair from the live feed + ETL guard (DECIDED 2026-12-02: Option A; repair done, guard committed locally)
The refresh run of 2026-11-29 (01:47-02:14 UTC: MagicBricks 127 of its 600 detail pages that day, SquareYards 66 of 88) stored thin records over
rich ones (null price/rent, empty images/specifications/amenities, city-only location, `listing_type` "unknown", empty project
configurations). The site still serves the last feed export (2026-11-28 run), so flipping it to the API would have changed 191 listing pages and
70 project pages. Owner decision: (1) one-time repair of the affected documents from the live feed, (2) an ETL guard so it cannot recur.
- Repair: `scripts/repair_from_feed.py` (+ `app/restore.py`, tests `tests/test_restore.py`). Dry run by default; `--apply` needs `HOMZ_ALLOW_WRITES=1`
  and a plan file from a dry run; it re-reads the planned documents in full, saves the BEFORE value of every field it touches to a backup JSON
  (outside any repo), then `$set`s only content fields, guarded by `scraped_at` / `last_seen_at`; never lifecycle fields, ids, `canonical_id`,
  `display_rank`, `feed_pos`, `site`. Every plan is verified: the patched document must reproduce the feed row on all content fields, otherwise
  it is reported and not written. `--revert <backup> --apply` restores the before values exactly. Idempotent. Run 2026-12-02: 191 `properties`
  + 70 `projects` documents (numbers by field in STATUS.md). The restored image records carry a `feed-restore://<role>/<n>` marker as their
  portal `url` when the original is unknown (the feed has only our blob URLs); the site never serves `url`.
- After ANY repair the derived steps must be re-run (they are a function of the stored content): `backfill_display_rank.py` (a stored `feed_pos`
  is never replaced, so order does not reshuffle), `backfill_site_plan.py`, `backfill_site_aggregates.py --with-location --with-comparison`, the
  catalogue build + `backfill_site_catalogue.py`, then purge the CDN tag `homz-api`.
- Guard: `src/homz/db/guard.py` in the scraper repo, branch `fix/etl-no-empty-overwrite` (commit b09b398, not pushed): an empty or placeholder
  incoming content value never replaces a non-empty stored one; a non-empty change, lifecycle fields and delisting are unaffected. Conservative
  consequence: a listing whose price genuinely becomes "on request" keeps its last price until a non-empty value arrives. Needs the owner's merge.
- Repair uses exact-feed semantics: for a repaired document EVERY differing content field is set to the feed value, including 14-20 documents where
  the stored value was richer than the feed (a RERA id, `recentUpdates` for 54 SquareYards projects). That is what "the site must look exactly the
  same" requires; the backup keeps the richer values should the owner prefer to keep them.

## 21. 807 projects were not served: legacy documents have no `is_active` field (RESOLVED 2026-12-03: code fix, projects use `is_active: {"$ne": false}`)
`projects` documents scraped before the freshness fields (SquareYards, 2026-08-09 and earlier) carry no `is_active` key at all: 620 residential +
187 commercial. The scraper's own project exporter treats them as active (`is_active: {$ne: False}`, vendor/feed.py) and the feed carries all
2,108; the API filters `is_active: True`, so `/v1/projects/<kind>/export` serves 913 + 391 = 1,304 of 2,108 and the catalogue, project pages and
sitemaps built from the API would lose 807 projects (and the 2 sale rows below). Options: (a) in the API use `{"$ne": False}` for projects
(code change in `app/catalog.py` project_filter / `readiness`, `app/sitecatalog.py`, index prefix still usable), no write; (b) backfill
`is_active: true` on those 807 documents (a lifecycle write, NOT covered by the repair authorisation). Recommended: (a).

## 22. What intentionally stays different from the feed after the repair
- 2 Sale rows are in the feed but not in the API: `squareyards:project:21135`, `squareyards:project:87856` have `canonical_id` set (dedupe marked them
  duplicates after the export; `listing_type: project`). Not undone (dedupe field). The site shows them today; the API will not.
- 3 projects are in the API but not in the feed: SquareYards 87772 (The Grand), 87800 (Urja Towers), 87857 (Vatika Sovereign Apartments); the
  11-29 scrape made them publishable (they were unpublishable at the export). Page set grows by 3.
- Freshness only: `lastSeenAt` / `updatedAt` are newer in Atlas for 2,084 rent + 148 sale + 107 project rows (the 11-29 sightings); accepted.
