# Status (2026-12-01, local only; conversions added the same day, see the last section)

Branch `feat/homz-api` in worktree `Homz-Scrape-api`. Not pushed, not deployed, no Atlas writes, no scraper code or workflow changes, Homzrealtor repo untouched.

## Done
- FastAPI service with all spec endpoints, envelope, cache headers and tags, query normalisation, guardrails (README maps each to the spec).
- Read-only Mongo wrapper (allow-list; `$out`/`$merge` blocked at any depth; only find/aggregate/count/explain/hello/ping).
- Vendored exporter transformer with drift check; `display_rank` logic; index plan; backfill, ensure-indexes and cache-refresh scripts (dry-run default, `--apply` needs `HOMZ_ALLOW_WRITES=1`, never run with `--apply` against Atlas).
- `vercel.json` (bom1, build-skip), `.python-version`, `.vercelignore`; draft workflow snippet in `docs/`.
- Benchmarks (`BENCHMARKS.md`), docs, decisions, owner checklist.

## Test results (measured)
| Run | Result |
|---|---|
| `pytest` offline (mongomock + committed feed sample) | 137 passed, 8 skipped (the opt-in live ones); with `RUN_LOCAL_MONGO=1` 145 passed, 0 skipped |
| `RUN_LOCAL_MONGO=1` (local mongod, real Decimal128, AsyncMongoClient, native `$median`) | all passed, 0 skipped |
| `RUN_ATLAS_TESTS=1` | **skipped: Atlas rejects the credentials (`bad auth`)**. Not run against Atlas at all. |
| `check_feed_roundtrip.py` (every feed row -> doc -> API mapping) | Sale 25,116 / Rent 15,121 / Commercial 572 / Pg 1 / Residential projects 1,531 / Commercial projects 577: **100.00% identical** |
| Local API vs feed list totals | identical: 25,116 / 15,121 / 572 / 1 / 1,531 / 577 (the repo's Dec-1 export; the proposal's ~20,957 / 12,945 / 549 / 1,463 / 635 are the older Oct/Nov numbers) |
| `check_rank_parity.py` (site's real TS sorts via node, real backfill path with `--feed-snapshot` data) | **exact row-for-row parity**: Sale 25,116 / Rent 15,121 / Commercial 572; new-row rule (after snapshotted, newest first) holds |
| `sync_vendor.py --check` | in sync |

## Index / query findings (local mongod 8.2.1, 40,810 + 2,108 docs, explain)
- Without the new indexes: **28 of 28** API query shapes do a COLLSCAN (docs examined = whole collection).
- With the 12 indexes: 27 of 28 are IXSCAN reading about 20 docs for a 20-row page; 1 (`rent` + price range, rank sort) keeps a small in-memory SORT (26 docs).
- First attempt (indexes without `_id` last) gave blocking in-memory sorts on 12 shapes, including `price_asc` examining all 25,118 keys; fixed by ending every index in `_id`.
- Existing Atlas indexes were not inspected (no access). `projects.scraped_at:-1` is included for the old export failure.
- **Atlas explain has not been run.** The local planner is 8.2; Atlas is 8.0.39 (same planner family, but treat as unconfirmed).

## Headline numbers (from BENCHMARKS.md; local, not Atlas)
- Sale detail response mean 3.6 KB (p95 6.7 KB) vs the old whole Sale segment 92.8 MB raw / 11.7 MB gzip. List page of 20 cards about 8 KB.
- Detail query ~0.8 ms p50 (local); list find ~1.3 ms; count ~7.5 ms; end-to-end detail 2.0 ms p50, list 12 ms p50 (in-process).
- Crawl simulation: 1,975 distinct URLs, 300 in flight: all 200 OK, peak concurrent Mongo ops **4 (= cap)**, 0 BUSY, Mongo connections +6 over baseline, about 240 ops/s offered, client p50 1.5 s (queueing behind the cap by design).
- `maxTimeMS=1` on heavy aggregates: 15/15 aborted as 503 `QUERY_TIMEOUT`, max 12.5 ms.
- Cold start (local, not Vercel): `import app.main` p50 655 ms; first request incl. connect 22 ms. Vercel cold start unmeasured.

## Guardrail checklist (spec 5.1)
| Guardrail | Status |
|---|---|
| maxTimeMS on every query | done, asserted by test over every endpoint |
| semaphore cap per instance | done (default 4), asserted under burst; excess waits max 3 s then 503 `BUSY` |
| small pool, short timeouts, one client | done (pool 5, select/connect 3 s, socket 6 s, module-level singleton) |
| projections everywhere | done, asserted (no query without a projection; `raw`, contact, unit configs, image internals excluded) |
| `is_active: true` on every query | done, asserted |
| allow-listed filters, max page 50, normalised queries | done (400 on unknown, 308 canonicalisation, page-depth cap 50,000 rows) |
| long cache + tags + refresh | done in code; **Vercel behaviour unverified until deploy** |
| read-only DB user | assumed; wrapper enforces it client-side; user creation is the owner's |
| Atlas alerts (2 GB, connections, ops/s) | owner action, not done |
| crawl simulation within limits | done locally (above); not on Atlas |

## Added for the HomzRealtor phase (2026-12-01)
- `GET /v1/properties/{category}/export` and `/v1/projects/{kind}/export` (page, limit <= 200): the full feed row (detail shape) in FEED order (rows with a `feed_pos` snapshot by position, rows added later after them by `_id`; new index `ix_api_feedpos`, 13 indexes in all), so the site can rebuild a segment. A first version returned `display_rank` order and a real site build showed 185 of 1,790 prerendered pages differ because some pages take the first N rows of the raw segment: raw order matters. Verified on the local mongod (backfill with `--feed-snapshot`, 12 indexes): every row of Sale 25,116 / Rent 15,121 / Commercial 572 / Residential projects 1,531 / Commercial projects 577 is **identical** to the feed row; order equals the feed order exactly (checked row by row). Not smaller than the feed: Sale 93.6 MB raw over 126 pages of ~0.9 MB (feed 93.3 MB raw, 12.2 MB gzip). Deep pages walk the rank index (page 126 examines ~25k index keys, measured 0.12 s locally); cached 1 day at the CDN, but a cold Sale load is ~1.6M index keys on Atlas: unmeasured there, see the site repo's STATUS.
- `GET /v1/freshness`: newest `scraped_at` per category/kind, replaces the feed manifest `generatedAt` the site read for sitemap `<lastmod>`.

## Known gaps / not done
- Never connected to Atlas: stored `sector`/`locality` string formats, real document sizes, real index list, Atlas explain and timings are unverified. All Atlas-dependent checks are written and skip cleanly.
- `display_rank`, `feed_kind` and the 12 indexes do not exist in Atlas; list endpoints return `RANK_NOT_READY` until the owner runs the backfill.
- In-group ordering: option (b) implemented (feed-position snapshot, DECISIONS_NEEDED #3); needs the one-time `--feed-snapshot` backfill by the owner.
- Vercel-side behaviours (cache tag honoured, purge latency, cold start, ignoreCommand in practice) need a deploy; marked VERIFY in README.
- The site (Homzrealtor) now uses the API in `HOMZ_DATA_SOURCE=api` mode (branch `feat/homz-api-data-layer`); see its `docs/HOMZ-API-PHASE-STATUS.md`. Not deployed.

## Conversions: every site page through the API (2026-12-01, second session)

Owner decision: HomzRealtor -> homz-api (CDN cached) -> Mongo on a miss -> CDN stores, purged after each scrape; no page reads a whole
segment in api mode. Derived data is precomputed in the post-scrape steps and stored (Option A); exact parity with the site's TypeScript is the gate.

| Conversion | What is stored / served | Gate and result (local mongod 8.2, `data/feed` of 2026-12-01) |
|---|---|---|
| 1 City market block (buy/rent hubs) | `app/siteplan/citymarket.py` (port of `buildCityMarket`), aggregate `properties:{sale,rent}:city_market` (5.6 / 5.5 KB) | `check_aggregate_parity.py --ported`: Sale 25,116, Rent 15,121, Commercial 572, Pg 1 rows: every aggregate identical, 0 differences |
| 2 Project catalogue | site's own TS run by the post-scrape builder; `site_projects` (2,108 projects + 11 aliases, 8.47 MB as JSON text), `projects:ggn:sectors`; endpoints `by-slug` (4.1 KB), `match`, catalogue pages (200 projects = 873 KB), `?sector=` | site `check-homz-api-parity-catalogue.mjs`: catalogue 2,108/2,108, by-slug 2,111/2,111, aliases 11/11, sectors 132/132, matchProject 1,684/1,684 candidates identical (1,052 hit a project) |
| 3 Corridor and locality hubs | slices ordered by `site.spos`; indexes `ix_api_site_corridor_spos`, `ix_api_site_locality_spos` | site `check-homz-api-parity-location-hubs.mjs`: 228/228 identical (units, properties, page count, liveHubHref, rendered trees of pages 1 and 2) |
| 4 Developer pages, locality guides, hub directory, other-area units, society markets, rate rows, calculators | society slices, stored `sector_counts`, `developer:dlf:rentals`, `properties:*:other_area_units`, `properties:*:society_markets`, `site:rate_rows`, `site:sector_bhk_market` | catalogue script: 570 developers x 3 functions 1,710/1,710, 26 developer page trees, 11 locality checks, 10/10 buy/rent blocks identical |
| 5 Filtered views | `site.f` keys, `/v1/properties/{category}/site-filter`, 7 indexes (type, beds, status, listing type, furnishing, text/golf, value) | `check_filter_parity.py`: 4 segments x 64 filter sets = 256, ids and order identical, 0 differences; site `check-homz-api-parity-filtered.mjs`: 125/125 static facet hub checks and 72/72 `/api/listings` queries identical |
| 6 No whole-segment readers | tripwire `HOMZ_API_SEGMENT_READS` in the site | `check-homz-api-no-segment-reads.mjs`: 38 routes, 0 whole-segment reads |

New endpoints: `site-filter`, `/v1/site/projects/{city}[/by-slug/{slug}|/match/{wanted}]`, `/v1/site/status`. New collections: `site_projects`.
New `site.*` fields: `f` (filter keys). New aggregates: `city_market`, `other_area_units`, `society_markets`, `developer:<slug>:rentals`, `site:rate_rows`,
`site:sector_bhk_market`, `projects:ggn:sectors`. Indexes: 35 in all (26 on `properties`, 6 on `projects`, 3 on `site_projects`). New scripts: `backfill_site_catalogue.py`,
`check_filter_parity.py`, `ts_filter_oracle.js`. Changed: `backfill_site_plan.py` writes per key (it wiped other steps' keys, fixed), `refresh_cache.py --derived`.

Index explain (local mongod, filtered view): IXSCAN with no COLLSCAN and no in-memory SORT for type, bedrooms (exact and N+), budget, possession, saleType, golf,
q, furnishing, investment grade and combinations; a `q` miss on Sale examines about 50,000 index keys and 0 documents (1.6 s locally), cached per query.
Atlas explain, sizes and timings remain unmeasured.

Tests: offline `pytest` 201 passed, 8 skipped (the opt-in live ones); `RUN_LOCAL_MONGO=1` see the final line of the site STATUS.
Open: `BUG-REVIEW.md` (site repo) O1-O12; DECISIONS_NEEDED #15-#19.

## Repair 2026-12-02: Atlas content restored from the live feed (Option A), ETL guard written
Atlas WAS written (owner-authorised, content fields only), see DECISIONS_NEEDED #20-#22. Still not pushed, not deployed.

**Source of truth.** The live feed (`homz-scrape.vercel.app/feed/<segment>/manifest.json` + parts, generatedAt 2026-11-29T07:33Z) equals the repo copy
`data/feed` row for row in all six Gurgaon segments (Sale 25,116, Rent 15,121, Commercial 572, Pg 1, Residential projects 1,531, Commercial
projects 577; 0 rows differ by position; the repo files are pretty-printed, hence larger on disk). Last published feed = the 2026-11-28 scheduled run.

**Before (API export vs feed, all rows).** Identical except: Sale 63 rows with content differences (all SquareYards `project:` units: price, images,
specifications, amenities, possession, location, RERA) + 53 feed rows missing (50 MagicBricks with `listing_type` "unknown", 1 filed as Commercial,
2 duplicates); Rent 77 rows (all MagicBricks: price "Price on Request", rentMonthly null, specifications empty, images 75, amenities 37, location
city-only 18, propertyType 18); Commercial 0; Residential projects 54 (+58 against Atlas); Commercial projects 10 (+12). Freshness-only
differences (accepted): Rent 2,084, Sale 97, projects 81+20. The API also did not serve 620 + 187 projects (DECISIONS_NEEDED #21).

**Repair run.** 191 `properties` (Sale 114: images 106, price 104, priceValue 103, projectStatus 101, possession 99, specifications 98, amenities 85,
listingType 51, location 27, reraId 20, reraStatus 15, interiorImages 11, masterPlan 1; Rent 77: price 77, rentMonthly 77, specifications 77, images
75, amenities 37, location 18, propertyType 18, interiorImages 2) and 70 `projects` (Residential 58, Commercial 12: priceList/size/BHKType/flats,
projectStatus, recentUpdates 54+12, possession, images 47+8, amenities 45+10, specifications 43+8, price 41+6, location 16+5, reraId 16+4 ...).
261 of 261 plans verified (patched document reproduces the feed row), 0 skipped, 261 written (matched 261, modified 261). 2 duplicates left alone.
**After.** Re-run of the comparison on the live API export (first request after the CDN purge, then cached): Sale 24,966 identical + 148
freshness-only + 2 not served (duplicates); Rent 13,037 identical + 2,084 freshness-only; Commercial 572 identical; Pg 1; projects: 0 content
differences, 85 + 22 freshness-only, 3 API-only projects, 807 not served (is_active). Content differences: **0** in properties and projects.
Documents with degraded data and no feed counterpart: none are served (every served property exists in the feed); 480 Atlas-only property documents
(179 sale, 301 rent) and 247 project documents are not served (inactive, duplicate or unpublishable; not broken down further); the 2026-11-24 Atlas snapshot is not accessible to
this work, so no older source was used.

**Derived steps re-run (all dry run first):** `backfill_display_rank.py --feed-snapshot <live feed>`: 144 properties + 10 projects updated, 0 new
`feed_pos` (a stored snapshot is never replaced, order unchanged); `backfill_site_plan.py`: sale 25,113 / rent 7,045 / commercial 486 documents
updated (positions shift because 51 restored rows are served again, price context and indexability follow the restored prices; the plan came out identical for three different `--now` values on rent); `backfill_site_aggregates.py --with-location --with-comparison`: written (one network timeout mid-run, re-run
completed it); project catalogue rebuilt from the live feed: 0 changes (it is computed from the feed). `GET /v1/site/status`: `ready: true`,
sale 25,114 served. CDN tag `homz-api` invalidated; a fresh request is a MISS, the next a HIT.

**Root cause (best evidence).** Every degraded document has `scraped_at` inside two windows of the 2026-11-29 run: MagicBricks 01:47-02:01 UTC
(127 of the 600 documents scraped that day, so 21%), SquareYards 02:02-02:14 (66 of 88, 75%); the 11-25..28 runs produced none. EVIDENCE: in
`Repository.upsert_property/_project` the fields price, rent_monthly, listing_type, property_type, amenities, specifications, images, location,
possession_status are written with an unconditional `$set` (the "current state" block), while descriptive fields are in a block stripped of
nulls. A thin parse therefore overwrote exactly those and left the older descriptive fields (`price_display` "28,000", `location_raw`,
`locality`, `description`) in place: the degraded documents are half old, half empty. The thin parse itself means the fetched page lacked the
detail markup the primary selectors need (`.mb-ldp__*`, the specs table, gallery); `raw_html_key` points at the stored HTML on the runner disk
(`data/raw`), which is gone. GUESS: the portals served an interstitial/lighter template or a partial block to the datacenter runner for part of the
crawl (`HOMZ_ABORT_ON_BLOCK` only stops on a recognised captcha/403 wall; whether the run was reported green is unknown to me); a template change is less likely because the
same parser was fine on 11-25..28 and on the first ~470 MagicBricks pages of the 11-29 run. Needs the failed `mb_sale` / `sy_projects` Actions logs.
The guard (scraper repo, `fix/etl-no-empty-overwrite`, b09b398, 26 tests, suite 389 passed) removes the effect, not the thin fetch.

Tests: offline `pytest` 212 passed, 8 skipped (11 new in `tests/test_restore.py`: restore from a degraded document, lifecycle fields never in a
patch, listing type, location specificity, image-record reuse, projects, idempotence, dry run -> apply -> revert on mongomock).
