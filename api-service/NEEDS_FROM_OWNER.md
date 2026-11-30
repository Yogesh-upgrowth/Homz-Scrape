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
- [ ] After the freeze (2026-12-02 15:45 IST) and after you approve: run, with a **write-capable** user,
  1. `python scripts/ensure_indexes.py` (dry run: review the plan, check it matches reality),
  2. `HOMZ_ALLOW_WRITES=1 python scripts/ensure_indexes.py --apply` (12 indexes; build time on 50k docs is short but it is a write),
  3. `python scripts/backfill_display_rank.py` (dry run: review distribution),
  4. `HOMZ_ALLOW_WRITES=1 python scripts/backfill_display_rank.py --apply` (sets only `display_rank` and project `feed_kind`),
  5. `python scripts/ensure_indexes.py --explain` against Atlas and confirm no `COLLSCAN` (the Atlas explain has never been run).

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
