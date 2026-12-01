# homz-api

Read-only, CDN-cached catalogue API over the Homz MongoDB warehouse (FastAPI, Python 3.12, built for
Vercel region `bom1`). It replaces "download the whole 40-90 MB feed segment to render one page" with
"fetch one record (about 3-5 KB) or one page of cards (about 8 KB)".

Spec: `HOMZ-API-ARCHITECTURE-PROPOSAL.md` (section numbers below refer to it). Status and known gaps:
`STATUS.md`. Decisions the owner should review: `DECISIONS_NEEDED.md`. Things only the owner can do:
`NEEDS_FROM_OWNER.md`. Measured numbers: `BENCHMARKS.md`.

**Local only.** Nothing here has been deployed, pushed, or written to Atlas.

**Every page of the site uses this API** (HomzRealtor -> homz-api (CDN cached) -> Mongo on a miss -> CDN stores; purge after each
scrape). What the site used to compute from a whole segment at request time (index plan, slugs, sorted position, price context,
aggregates, the project catalogue, filter keys) is precomputed in the post-scrape steps below and stored in Mongo, so a page needs
one record, one page of rows or one small aggregate. Exact parity with the site's TypeScript is the gate for every precomputed value
(section "Parity gates").

## Run

```bash
cd api-service
python -m venv .venv && .venv/Scripts/pip install -r requirements-dev.txt     # Windows; use bin/ on *nix
HOMZ_MONGODB_URI=<read-only uri> HOMZ_MONGODB_DATABASE=homz .venv/Scripts/python -m uvicorn index:app --port 8000
# docs: http://127.0.0.1:8000/v1/docs
```

## Test

```bash
.venv/Scripts/python -m pytest -q                       # offline: mongomock + committed feed sample, ~10 s
RUN_LOCAL_MONGO=1 .venv/Scripts/python -m pytest -q -s tests/test_live_backends.py   # local mongod (see below)
RUN_ATLAS_TESTS=1 .venv/Scripts/python -m pytest -q -s tests/test_live_backends.py   # Atlas, READ-ONLY, opt-in
python scripts/check_feed_roundtrip.py                  # every exported feed row through the mapping (100% expected)
python scripts/check_rank_parity.py                     # display_rank vs the site's real TS sorts, via node
python scripts/sync_vendor.py --check                   # vendored exporter == src/homz
```

Parity gates (need node and the site repo next to this one; they read `data/feed`, never Atlas):

```bash
python scripts/check_plan_parity.py                      # index plan, slugs, price context, similar units vs the site's TS
python scripts/check_aggregate_parity.py --ported        # facets, meta, counts, location hubs, city cuts, city market, sitemap, sector psf: 4 segments
python scripts/check_comparison_parity.py                # unit comparison block
python scripts/check_filter_parity.py --uri mongodb://127.0.0.1:27099 --database homz_site   # 256 filter sets vs the real filterProperties, ids and order
# site repo: scripts/check-homz-api-parity-{catalogue,location-hubs,filtered}.mjs and check-homz-api-no-segment-reads.mjs
```

Local mongod for explain/benchmarks (loads synthetic docs rebuilt from `data/feed`, refuses non-local URIs):

```bash
mongod --dbpath <dir> --port 27099 --bind_ip 127.0.0.1
python scripts/load_local_mongo.py --uri mongodb://127.0.0.1:27099 --db homz_bench --indexes
python scripts/ensure_indexes.py --uri mongodb://127.0.0.1:27099 --database homz_bench --explain
python scripts/benchmark.py        # rewrites BENCHMARKS.md
```

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `HOMZ_MONGODB_URI` | (required) | **Read-only** Atlas user URI. Never commit. |
| `HOMZ_MONGODB_DATABASE` | `homz` | |
| `HOMZ_PUBLISHED_CITIES` | `gurgaon` | cities served (the exporter's `feed_cities`, but as stored city values) |
| `HOMZ_FEED_CITIES` | `ggn` | same switch the vendored exporter reads; keep equal to the scraper's |
| `HOMZ_PLACEHOLDER_PATH` | unset | Leave **unset**: the current feed has no placeholder image (3,308 sale rows have `images: []`) |
| `API_MAX_POOL_SIZE` | 5 | Mongo pool per instance |
| `API_MAX_CONCURRENT_QUERIES` | 4 | semaphore per instance |
| `API_MAX_TIME_MS` / `API_COUNT_MAX_TIME_MS` | 4000 / 3000 | `maxTimeMS` on every query |
| `API_SERVER_SELECTION_TIMEOUT_MS`, `API_CONNECT_TIMEOUT_MS`, `API_SOCKET_TIMEOUT_MS` | 3000 / 3000 / 6000 | short driver timeouts |
| `API_SEMAPHORE_WAIT_S` | 3.0 | wait for a slot, then 503 `BUSY` + `Retry-After` |
| `API_MAX_PAGE_SIZE`, `API_DEFAULT_PAGE_SIZE`, `API_MAX_SKIP` | 50, 20, 50000 | pagination caps |
| `API_EXPORT_MAX_PAGE_SIZE` | 200 | cap for `/export` (full rows, about 0.4 MB per 200 sale rows) |
| `API_SITEMAP_PAGE_SIZE` | 5000 | ids per sitemap page |
| `API_CACHE_CONTROL` | `s-maxage=86400, stale-while-revalidate=604800` | |
| `API_RANK_FALLBACK` | off | compute order in Python when `display_rank` is absent (tests/migration only, flagged by header) |
| `API_MEDIAN_NATIVE` | on | uses `$median` (MongoDB 7.0+; Atlas Flex is 8.0) |

## Endpoints (all GET)

```
/v1/properties/{category}/{id}        category = sale|rent|commercial|pg        id URL-encoded (it contains ':')
/v1/projects/{kind}/{id}              kind = residential|commercial
/v1/properties/{category}?city&locality&sector&type&bedrooms&minPrice&maxPrice&sort&page&limit
/v1/projects/{kind}?city&sector&status&sort&page&limit
/v1/properties/{category}/facets?city
/v1/properties/{category}/export?page&limit<=200   full feed rows in FEED order (feed_pos snapshot first, then new rows by _id); the site's segment-shaped consumers
/v1/projects/{kind}/export?page&limit<=200            same for projects (rows carry `id`; rank order = feed order)
/v1/stats/sectors?category&city
/v1/freshness                          newest scraped_at per category/kind (the site's sitemap <lastmod>; replaces the feed manifest generatedAt)
/v1/sitemap/{sale|rent|commercial|pg|project-residential|project-commercial}?page
/v1/health[?deep=1]

# the site plan (stored, precomputed: see "Post-scrape steps")
/v1/properties/{category}/by-slug/{slug}      the record a unit URL resolves to (first in segment order), with its `site` decisions
/v1/properties/{category}/by-ids?ids=a,b      up to 30 ids, segment order
/v1/properties/{category}/by-tail/{tail}      moved-slug redirect: ids sharing an 8-character id tail
/v1/properties/{category}/site-page?page&limit<=100            one page of the site's SORTED segment (unfiltered pagination)
/v1/properties/{category}/site-filter?q&type&bedrooms&budget&possession&saleType&golf&investmentGrade&sector&corridor&locality&furnishing&page&limit
                                              the site's filtered view (filterProperties semantics) in sorted order; canonical query enforced (308), unknown key 400
/v1/properties/{category}/slice?sector|society|society_slug|corridor|locality&order=pos|spos&page&limit<=200   bounded slices for hubs and project pages
/v1/site/aggregates/{id}                      stored aggregate, e.g. properties:sale:city_market, properties:rent:location_hubs
/v1/site/projects/{city}/by-slug/{slug}       project catalogue record + canonical slug (a collapsed duplicate resolves to its survivor)
/v1/site/projects/{city}/match/{wanted}       matchProject(): exact slug, else the first catalogue-order project that starts with / is a prefix of `wanted`
/v1/site/projects/{city}?sector&page&limit<=200   the catalogue (or one sector) in catalogue order
/v1/sitemap/{category}/units?page             sitemap unit slugs (site.in_sitemap) with lastmod
/v1/site/status                               operator gate: is the derived data complete? (never cached)
```

Envelope: `{success,data}` / `{success,data,pagination{page,limit,total,hasNextPage}}` /
`{success:false,error{code,message}}`. Error codes: `NOT_FOUND` (404, incl. delisted), `INVALID_ID`,
`INVALID_PARAMETER` (400), `BUSY`, `QUERY_TIMEOUT`, `UPSTREAM_UNAVAILABLE`, `RANK_NOT_READY` (503), `INTERNAL_ERROR`.

Detail rows are the exporter's feed row verbatim (camelCase, same keys and order); project rows add `id`.
Cards: properties `id,title,price,priceValue,rentMonthly,location,bedrooms,propertyType,areaValue,image,reraStatus`
(`id`+`title` are the slug inputs of the site's `slugForProperty`); projects `id,projectTitle,price,location,BHKType,size,projectStatus,possession,image,reraStatus`.
Sort: `rank` (default, `display_rank`), `price_asc`, `price_desc`, `newest`. Bedrooms: `3`, `4+`, `1rk`.

### Post-scrape steps (all dry-run by default; `--apply` needs `HOMZ_ALLOW_WRITES=1`; never run against Atlas by tooling)

| Order | Step | Writes | Parity gate |
|---|---|---|---|
| 1 | `ensure_indexes.py` | 35 indexes (26 properties, 6 projects, 3 site_projects) | `--explain`: no COLLSCAN, no in-memory SORT (local mongod) |
| 2 | `backfill_display_rank.py [--feed-snapshot]` | `display_rank`, `feed_pos`, project `feed_kind` | `check_rank_parity.py` |
| 3 | `backfill_site_plan.py` | `site.{pos,spos,slug,tail,sector,society,society_slug,indexable,reasons,canonical_slug,posting_ids,project_record,price_ctx,similar,in_sitemap,f}`; per-key writes (other steps' keys are never touched) | `check_plan_parity.py`, `check_filter_parity.py` |
| 4 | `backfill_site_aggregates.py --with-location --with-comparison` | `site_aggregates` (facets, meta, sector/corridor/locality counts, location_hubs, city_cuts, city_market, sitemap, sector_psf), `site.corridor`, `site.locality`, `site.comparison` | `check_aggregate_parity.py --ported`, `check_comparison_parity.py` |
| 5 | site repo `build-derived-aggregates.mjs` then `backfill_site_catalogue.py --from <dir>` | `site_projects` (catalogue, one document per project, JSON text), `site_aggregates` (`projects:ggn:sectors`, `properties:{sale,rent}:other_area_units`, `properties:{sale,rent}:society_markets`, `developer:<slug>:rentals`) | site repo `check-homz-api-parity-catalogue.mjs` (the builder runs the site's own code, so parity is by construction; the script proves the API serves it unchanged) |
| 6 | `GET /v1/site/status` | nothing | must say `ready: true` |
| 7 | `refresh_cache.py --derived` | Vercel CDN purge by tag | |

Why step 5 is a node step: the catalogue is the result of `normalizeProject`, de-duplication, HARERA, owner overrides and overview
cleaning, which live in the site repo and change with its content files. Running the site's own code makes parity exact by
construction and avoids a second implementation that drifts; this repo only stores and serves the result.
Clock-dependent decisions (freshness windows, registrations without a catalogue record, "fresh" rental counts) are as old as the
last run: run steps 3-7 daily, not only after a scrape (`BUG-REVIEW.md` O1 in the site repo).

### Query normalisation

One filter combination = one cache entry. Names are allow-listed (anything else is 400), values are
lower-cased and validated, defaults (`page=1`, `limit=20`, `sort=rank`) dropped, keys sorted. A request
whose query string is not already in that form gets a `308` to the canonical URL, so the CDN never holds
two entries for one answer. Callers should build canonical URLs directly (`app/params.py: canonical_query`).

## Architecture and how it maps to the proposal

| Proposal | Where |
|---|---|
| 4.1 detail = exporter transformer | `app/vendor/*` are mechanical copies of `src/homz/{common,enrichment,services,db}` (imports rewritten; `scripts/sync_vendor.py --check` and a test fail on drift). `app/mapping.py` calls `to_listing_feed_record` / `to_feed_record` unchanged. |
| 4.2 cards, filters, limit 50 | `app/params.py`, `app/catalog.py` |
| 4.3 aggregates | `catalog.facets / sector_stats / sitemap` (aggregations run in Mongo) |
| 4.4 envelope | `app/errors.py`, handlers in `app/main.py` |
| 5 indexes | `app/indexes.py`, `scripts/ensure_indexes.py` (dry-run, `--explain`) |
| 5.1 guardrails | `app/db.py` (one client/instance, pool 5, short timeouts, `maxTimeMS` on every op, semaphore, 503 instead of unbounded queueing), `app/readonly.py` (allow-list wrapper; no write method is reachable), projections in `app/mapping.py` / `app/catalog.py`, `is_active: true` on every query, allow-listed params, page cap 50 |
| 6 display_rank | `app/rank.py` (logic), `scripts/backfill_display_rank.py` (backfill with `--feed-snapshot` = in-group order from the current feed position, then post-scrape mode), `scripts/check_rank_parity.py` (vs the site's TS) |
| 7 caching | `Cache-Control` + `Vercel-Cache-Tag` in `app/main.py`; `scripts/refresh_cache.py` purges tags; draft CI steps in `docs/refresh-workflow-draft.yml` |

Cache tags per response: `homz-api`, `properties:<category>` or `projects:<kind>`, plus `property:<id>` /
`project:<id>` on details and `aggregates` / `sitemap` on aggregates; site-plan responses add `site`, the stored catalogue adds
`projects:site` and `project:<slug>`. `refresh_cache.py --derived` purges `site`, `projects:site`, `aggregates`, `sitemap`. Errors: 400/404 `s-maxage=60`, 5xx `no-store`.

## Vercel facts (checked against vercel.com/docs on 2026-12-01)

- **FastAPI**: Vercel detects a `FastAPI` instance named `app` at `app.py|index.py|server.py|main.py|...`; this
  project uses `index.py`. Python 3.12 is the default; pinned in `.python-version`. Bundle limit 500 MB.
- **Region**: `"regions": ["bom1"]` in `vercel.json`.
- **Build skip**: `"ignoreCommand": "git diff --quiet HEAD^ HEAD ./"` (exit 0 = skip, exit 1 = build; runs in the
  project root directory, so only commits touching `api-service/` rebuild). Scraper commits under `data/` skip.
- **CDN caching**: `Cache-Control: s-maxage=…, stale-while-revalidate=…` is consumed by Vercel's CDN (the browser sees
  `max-age=0`); `Vercel-CDN-Cache-Control` / `CDN-Cache-Control` take priority if ever added.
- **Cache tags**: response header **`Vercel-Cache-Tag`**, comma-separated; tags are case-sensitive, may not contain commas,
  max 256 UTF-8 bytes, max 128 tags per response, max 16 tags per bulk API call.
- **Invalidate by tag**: `POST https://api.vercel.com/v1/edge-cache/invalidate-by-tags?projectIdOrName=<p>&teamId=<t>`,
  bearer token, body `{"tags":[...],"target":"production"}`; also `vercel cache invalidate --tag` and
  `invalidateByTag()` in `@vercel/functions`. *Invalidate* marks entries stale and refreshes in the background (no stampede);
  *delete* (`dangerously-delete-by-tag`) is the foreground variant and is deliberately not used. Purge rate limit via the REST
  API follows the REST API limits.
- **VERIFY (could not be confirmed without a deploy)**: that `Vercel-Cache-Tag` is honoured on a FastAPI function response in
  this exact project setup; that the stale-while-revalidate window of 7 days is accepted as written; purge latency.
  Fallback in the proposal (6 h cache, no purge) needs only `API_CACHE_CONTROL`.
