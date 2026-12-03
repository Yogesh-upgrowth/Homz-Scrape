# Needs from the owner (only you can do these)

Nothing below was done or attempted by the implementation. Order matters.

## Atlas (no deploy involved)
- [ ] **Rotate the Atlas database password** (it was exposed earlier). Note: the URI in `Homz-Scrape/.env` already fails authentication (`bad auth`), so it may have been rotated; update every place that holds it (GitHub Actions secret, local `.env`).
- [ ] **Create a read-only database user for the API** (Database Access > custom role: `find` on `homz.properties` and `homz.projects` only; no `createIndex`, no writes). Send the new `mongodb+srv://` URI to whoever sets Vercel env vars; do not paste it in chat or commit it. Re-run the opt-in checks with it: `RUN_ATLAS_TESTS=1 python -m pytest -q -s tests/test_live_backends.py` (they read the scraper `.env`, or set `HOMZ_MONGODB_URI` for the shell).
- [ ] **Atlas alerts** (Project > Alerts; confirm the exact alert names Flex offers):
  - data size / disk usage at **2 GB** (Flex cap 5 GB; about 330 MB on disk today),
  - connections above about 400,
  - sustained high operations per second.
  Test-fire or otherwise confirm them (acceptance check in proposal 5.1).
- [ ] **Verify Flex limits and pricing** on Atlas' current Flex page (the ~500 connections, ~500 ops/s, ~$30 monthly ceiling in the proposal are marked "believed"). The crawl simulation in BENCHMARKS.md offered about 240 Mongo ops/s from one instance with a connection peak of +6.
- [ ] **Snapshot first**: take an Atlas snapshot (or confirm continuous backup) before any write below. Every step only adds fields, collections or indexes; the snapshot is the rollback.
- [ ] After the freeze (2026-12-02 15:45 IST) and after you approve: run, with a **write-capable** user, each step as a dry run first, read it, then `--apply` (all need `HOMZ_ALLOW_WRITES=1`):
  1. `scripts/ensure_indexes.py` (35 indexes: 26 `properties`, 6 `projects`, 3 `site_projects`; build time and write amplification unmeasured on Atlas, see the site repo `docs/BUG-REVIEW.md` O3), then `--explain` and confirm no COLLSCAN and no in-memory SORT,
  2. `scripts/backfill_display_rank.py --feed-snapshot` (right before the flip; `data/feed` must equal what the site serves),
  3. `scripts/backfill_site_plan.py` (slug, sorted position, index plan, filter keys; per-key writes, safe to repeat),
  4. `scripts/backfill_site_aggregates.py --with-location --with-comparison`,
  5. in the site repo `node scripts/build-derived-aggregates.mjs --out derived`, then `scripts/backfill_site_catalogue.py --from derived`,
  6. `GET /v1/site/status` must say `"ready": true` before anything is pointed at the API,
  7. `scripts/refresh_cache.py --derived --apply`.
  The parity gates (`check_aggregate_parity.py --ported`, `check_filter_parity.py`) read whole collections: run them against a snapshot RESTORE, not the live cluster.
- [ ] Decide where the derived-data builder runs (DECISIONS_NEEDED #15) and schedule steps 3-7 **daily** (clock-dependent decisions, DECISIONS_NEEDED #16).

## Vercel (after the freeze ends)
- [ ] Create the Vercel project **`homz-api`**: Git repo = Homz-Scrape, **Root Directory = `api-service`**, Framework preset = FastAPI/Other, region `bom1` (already in `vercel.json`), Python 3.12.
- [ ] Add env vars (Production + Preview): `HOMZ_MONGODB_URI` (the read-only user), `HOMZ_MONGODB_DATABASE=homz`, `HOMZ_PUBLISHED_CITIES=gurgaon`, `HOMZ_FEED_CITIES=ggn`. Leave `HOMZ_PLACEHOLDER_PATH` unset unless you decide otherwise (DECISIONS_NEEDED #10).
- [ ] Confirm the **ignored build step** works as intended on the first scraper-only commit (it should skip) and on an `api-service/` commit (it should build).
- [ ] Keep the existing Vercel firewall bot rules in front of the API; add a general rate rule if distinct-URL crawling appears.
- [ ] Create a Vercel API token (scope: cache purge on `homz-api`) and add GitHub secrets `VERCEL_API_TOKEN`, `VERCEL_PROJECT_ID`, `VERCEL_TEAM_ID` for the refresh step.
- [ ] After the first deploy, verify the items marked VERIFY in README.md: `Vercel-Cache-Tag` honoured on this function, `x-vercel-cache` HIT/STALE behaviour, a tag purge actually refreshing a cached record.

## Pipeline (later, separate approval)
- [ ] Review `docs/refresh-workflow-draft.yml` and merge those two steps into the scrape job **only** after the API is live; the real workflow file was not touched and stays disabled.
- [ ] Decide DECISIONS_NEEDED #3 (in-group order) before cut-over.
- [ ] Re-enable the refresh workflow only after fixing the known `mb_sale` / `sy_projects` failures (out of scope here).

## Data repair and ETL guard (2026-12-02)
- [ ] The Atlas repair was applied (191 `properties` + 70 `projects`, content fields only) and the derived steps were re-run. The BEFORE values are in a local backup JSON (`repair-backup-20261202T014235Z.json`, kept outside the repos); copy it somewhere safe. Exact revert: `HOMZ_ALLOW_WRITES=1 python scripts/repair_from_feed.py --revert <backup> --apply`. The 2026-12-01 Atlas snapshot predates it.
- [ ] Decide DECISIONS_NEEDED #21 (807 projects without `is_active`): without it the API serves 1,304 of 2,108 projects.
- [ ] Review and merge the guard: scraper repo, branch `fix/etl-no-empty-overwrite` (commit b09b398, local, not pushed). Until it is merged, every refresh run can degrade documents again; after each run the same dry run (`repair_from_feed.py --feed-dir <live feed>`) lists what changed.
- [ ] Daily derived steps must follow any repair or scrape: `backfill_display_rank.py --feed-snapshot <live feed dir>` (never reshuffles: stored `feed_pos` is kept), `backfill_site_plan.py`, `backfill_site_aggregates.py --with-location --with-comparison`, catalogue build + `backfill_site_catalogue.py`, then `vercel cache invalidate --tag homz-api`.
- [ ] Failed GitHub Actions logs for `mb_sale` / `sy_projects` of the 2026-11-29 run (and the run summary) would confirm the root cause (STATUS.md, "Repair 2026-12-02").
