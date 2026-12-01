# Status (2026-12-01, local only)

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
- The site (Homzrealtor) was not changed; its use of the API is a later phase.
