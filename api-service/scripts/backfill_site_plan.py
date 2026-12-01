"""Compute and store the site's whole-segment decisions on every listing (`site` subdocument). Post-scrape step.

    python scripts/backfill_site_plan.py                       # DRY RUN: counts, distribution, diff vs stored; no writes
    python scripts/backfill_site_plan.py --categories sale     # one category
    HOMZ_ALLOW_WRITES=1 python scripts/backfill_site_plan.py --apply   # owner only (never run against Atlas by tooling)

Same pattern as backfill_display_rank.py (dry-run default, `--apply` needs HOMZ_ALLOW_WRITES=1, only changed
documents are written, only the `site` field is ever touched). It must run AFTER display_rank / feed_pos exist
(segment order = /export order = feed_pos snapshot first, then new rows by _id) and AFTER every scrape, because
the plan depends on the whole segment (duplicates, photo sharing, sector medians, freshness vs the newest scrape).

All the logic lives in app/siteplan (pure; parity-checked against the site's TypeScript by
scripts/check_plan_parity.py). Reads documents only from Mongo; the feed files are not used.

Stored `site` subdocument (v 1): f (filter keys: site/filterkeys.py), pos, spos, slug, tail, sector, society, indexable, reasons, canonical_slug,
posting_ids (only on the posting that represents a unit), project_record, price_ctx, similar, in_sitemap; or
{v, hidden:true, slug, in_sitemap} for a hidden listing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from _common import connect_readonly, raw_client, resolve_uri  # noqa: E402

from app import mapping  # noqa: E402
from app.catalog import property_filter  # noqa: E402
from app.config import Settings  # noqa: E402
from app.localenv import mask_uri  # noqa: E402
from app.main import _json_default  # noqa: E402
from app.params import CATEGORY_SLUGS, ListQuery  # noqa: E402
from app.siteplan.build import build_site_plan  # noqa: E402
from app.writeguard import add_apply_flag, require_apply_allowed  # noqa: E402

BATCH = 500
# every key build_site_plan() can emit; the plan owns exactly these. Other steps own site.corridor / site.locality /
# site.comparison (backfill_site_aggregates.py): a plan re-run must not wipe them, so writes are per key.
PLAN_KEYS = frozenset({"v", "hidden", "pos", "spos", "slug", "tail", "sector", "society", "society_slug", "indexable", "reasons",
                       "canonical_slug", "posting_ids", "project_record", "price_ctx", "similar", "in_sitemap", "f"})


def plan_update(stored: dict | None, site: dict) -> dict | None:
    """The per-key Mongo update that turns the stored `site` into the plan, or None when the plan keys already match.
    Only plan-owned keys are set or unset; any other key under `site` is left alone."""
    stored = stored or {}
    sets = {f"site.{k}": v for k, v in site.items() if stored.get(k, _MISSING) != v}
    unsets = {f"site.{k}": "" for k in PLAN_KEYS if k in stored and k not in site}
    if not sets and not unsets:
        return None
    upd: dict = {}
    if sets:
        upd["$set"] = sets
    if unsets:
        upd["$unset"] = unsets
    return upd


_MISSING = object()


def segment_rows(db, category: str, settings: Settings, limit: int | None = None) -> list[tuple[dict, dict]]:
    """[(doc, feed row)] of one category in segment order (the order /export serves)."""
    flt = property_filter(category, ListQuery(), settings)
    cursor = db["properties"].find(flt, mapping.PROPERTY_PROJECTION | {"site": 1}, max_time_ms=120000)
    docs = list(cursor)
    docs.sort(key=lambda d: (d.get("feed_pos") is None, d.get("feed_pos") if d.get("feed_pos") is not None else 0, d["_id"]))
    out = []
    for d in docs:
        row = mapping.property_row(d)
        if row is not None:
            # the site reads these rows as JSON (Decimal -> number, exactly like the API response)
            out.append((d, json.loads(json.dumps(row, default=_json_default))))
    if limit:
        out = out[:limit]
    return out


def run(db, *, raw_db=None, apply: bool = False, now: datetime | None = None, categories=("sale", "rent", "commercial", "pg"),
        settings: Settings | None = None, limit: int | None = None) -> dict:
    settings = settings or Settings.from_env()
    now = now or datetime.now(timezone.utc)
    summary: dict = {}
    for cat in categories:
        pairs = segment_rows(db, cat, settings, limit)
        by_id = {row["id"]: doc for doc, row in pairs}
        plan = build_site_plan([row for _, row in pairs], CATEGORY_SLUGS[cat], now)
        changed = []
        dist: Counter = Counter()
        for rid, site in plan.items():
            doc = by_id.get(rid)
            if doc is None:
                continue
            if site.get("hidden"):
                dist["hidden"] += 1
            else:
                dist["indexable" if site["indexable"] else "not_indexable"] += 1
                dist["in_sitemap"] += 1 if site["in_sitemap"] else 0
                dist["duplicates"] += 1 if site["canonical_slug"] else 0
                for r in site["reasons"]:
                    dist[f"reason:{r}"] += 1
            upd = plan_update(doc.get("site"), site)
            if upd is not None:
                changed.append((doc["_id"], upd))
        if apply and changed:
            from pymongo import UpdateOne

            for i in range(0, len(changed), BATCH):
                raw_db["properties"].bulk_write(
                    [UpdateOne({"_id": did}, upd) for did, upd in changed[i : i + BATCH]], ordered=False
                )
        summary[cat] = {"served": len(pairs), "planned": len(plan), "to_update": len(changed), "distribution": dict(sorted(dist.items()))}
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uri")
    ap.add_argument("--database")
    ap.add_argument("--categories", default="sale,rent,commercial,pg")
    ap.add_argument("--now", help="ISO instant for the freshness rules (default: now, UTC); pin it for reproducible runs")
    ap.add_argument("--limit", type=int, help="only the first N rows of each segment (tests)")
    add_apply_flag(ap)
    args = ap.parse_args()
    apply = require_apply_allowed(args)
    uri = resolve_uri(args.uri)
    dbname = args.database or os.environ.get("HOMZ_MONGODB_DATABASE", "homz")
    now = datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc)
    ro, error = connect_readonly(uri)
    print(f"== backfill_site_plan [{'APPLY' if apply else 'DRY RUN (no writes)'}] db={dbname} uri={mask_uri(uri)} now={now.isoformat()}")
    if ro is None:
        print(f"!! cannot connect: {error}")
        return 1
    raw_db = raw_client(uri)[dbname] if apply else None
    summary = run(ro[dbname], raw_db=raw_db, apply=apply, now=now, categories=tuple(args.categories.split(",")), limit=args.limit)
    for cat, s in summary.items():
        print(f"  {cat}: served={s['served']} planned={s['planned']} {'updated' if apply else 'would update'}={s['to_update']}")
        print(f"      {s['distribution']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
