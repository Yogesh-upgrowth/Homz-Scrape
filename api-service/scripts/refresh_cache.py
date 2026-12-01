"""Post-scrape step: invalidate Vercel CDN cache tags for what changed.

    python scripts/refresh_cache.py --categories sale,rent            # DRY RUN: prints the tags
    python scripts/refresh_cache.py --since-hours 36                  # DRY RUN: finds changed ids (read-only)
    HOMZ_ALLOW_WRITES=1 VERCEL_API_TOKEN=... python scripts/refresh_cache.py --since-hours 36 --apply

Uses the documented REST call (checked 2026-12-01, vercel.com/docs/rest-api/edge-cache/invalidate-by-tag):
    POST https://api.vercel.com/v1/edge-cache/invalidate-by-tags?projectIdOrName=<p>&teamId=<t>
    Authorization: Bearer <token>   body: {"tags": [...], "target": "production"}
Invalidate (not delete): cached entries are served stale while revalidated in the background, so a
purge never causes a stampede on Atlas. Limits: 256 bytes/tag, 16 tags per bulk call.

If many ids changed, only the category/kind tags are invalidated (they cover every response of that
category, details included). Failure is non-fatal with --best-effort: the 1-day s-maxage is the safety net.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
from _common import connect_readonly, resolve_uri  # noqa: E402

from app.localenv import mask_uri  # noqa: E402
from app.writeguard import add_apply_flag, require_apply_allowed  # noqa: E402

API = "https://api.vercel.com/v1/edge-cache/invalidate-by-tags"
MAX_TAGS_PER_CALL = 16
MAX_TAG_BYTES = 256
ID_TAG_LIMIT = 400  # above this many changed records, purge category tags only
PROPERTY_CATEGORY_BY_TYPE = {
    "sale": "sale", "resale": "sale", "new_launch": "sale", "project": "sale",
    "rent": "rent", "commercial": "commercial", "pg": "pg",
}


def chunks(items: list[str], n: int):
    for i in range(0, len(items), n):
        yield items[i:i + n]


#: responses of the derived data (site plan, aggregates, stored project catalogue) carry these tags; a derived step that
#: wrote anything must purge them even when no listing changed (the plan depends on the clock and on the whole segment)
DERIVED_TAGS = {"aggregates", "sitemap", "site", "projects:site"}


def build_tags(categories: set[str], property_ids: dict[str, set[str]], project_ids: dict[str, set[str]], derived: bool = False) -> list[str]:
    tags = {"aggregates", "sitemap"}
    if derived:
        tags |= DERIVED_TAGS
    for c in categories:
        tags.add(f"properties:{c}" if c in {"sale", "rent", "commercial", "pg"} else f"projects:{c}")
    total = sum(map(len, property_ids.values())) + sum(map(len, project_ids.values()))
    if total <= ID_TAG_LIMIT:
        for cat, ids in property_ids.items():
            tags |= {f"property:{i}" for i in ids}
        for kind, ids in project_ids.items():
            tags |= {f"project:{i}" for i in ids}
    ok = [t for t in sorted(tags) if "," not in t and len(t.encode()) <= MAX_TAG_BYTES]
    return ok


def changed_since(db, hours: float) -> tuple[set[str], dict[str, set[str]], dict[str, set[str]]]:
    from app.mapping import PROJECT_PROJECTION  # noqa: F401  (documented projection family)

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    flt = {"$or": [{"scraped_at": {"$gte": cutoff}}, {"last_seen_at": {"$gte": cutoff}}, {"delisted_at": {"$gte": cutoff}}]}
    cats: set[str] = set()
    pids: dict[str, set[str]] = {}
    for d in db["properties"].find(flt, {"listing_type": 1}, max_time_ms=60000).limit(5000):
        cat = PROPERTY_CATEGORY_BY_TYPE.get(d.get("listing_type"))
        if cat:
            cats.add(cat)
            pids.setdefault(cat, set()).add(d["_id"])
    prj: dict[str, set[str]] = {}
    for d in db["projects"].find(flt, {"feed_kind": 1}, max_time_ms=60000).limit(5000):
        kind = d.get("feed_kind") or "residential"
        cats.add(kind)
        prj.setdefault(kind, set()).add(d["_id"])
    return cats, pids, prj


def post(tags: list[str], token: str, project: str, team: str | None) -> tuple[int, str]:
    url = f"{API}?projectIdOrName={project}" + (f"&teamId={team}" if team else "")
    body = json.dumps({"tags": tags, "target": "production"}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read().decode()[:200]
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:200]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--categories", default="", help="comma list of sale,rent,commercial,pg,residential,commercial-projects")
    ap.add_argument("--since-hours", type=float)
    ap.add_argument("--uri")
    ap.add_argument("--best-effort", action="store_true")
    ap.add_argument("--derived", action="store_true",
                    help="also purge the derived-data tags (site, projects:site, aggregates, sitemap) even when no listing changed: "
                         "use after backfill_site_plan / backfill_site_aggregates / backfill_site_catalogue")
    add_apply_flag(ap)
    args = ap.parse_args()
    apply = require_apply_allowed(args)

    cats = {c.strip() for c in args.categories.split(",") if c.strip()}
    cats = {"commercial" if c == "commercial-projects" else c for c in cats}
    pids: dict[str, set[str]] = {}
    prj: dict[str, set[str]] = {}
    if args.since_hours:
        uri = resolve_uri(args.uri)
        ro, error = connect_readonly(uri)
        print(f"== changed since {args.since_hours}h (read-only) uri={mask_uri(uri)}")
        if ro is None:
            print(f"!! cannot read Mongo ({error}); falling back to purging every category")
            cats |= {"sale", "rent", "commercial", "pg", "residential"}
        else:
            c2, pids, prj = changed_since(ro[os.environ.get("HOMZ_MONGODB_DATABASE", "homz")], args.since_hours)
            cats |= c2
    if not cats and not args.derived:
        print("nothing to purge")
        return 0
    tags = build_tags(cats, pids, prj, derived=args.derived)
    print(f"== refresh_cache [{'APPLY' if apply else 'DRY RUN (no request sent)'}] {len(tags)} tag(s), {len(list(chunks(tags, MAX_TAGS_PER_CALL)))} call(s)")
    for t in tags[:30]:
        print("  ", t)
    if len(tags) > 30:
        print(f"   ... +{len(tags) - 30} more")
    if not apply:
        return 0
    token = os.environ.get("VERCEL_API_TOKEN", "")
    project = os.environ.get("VERCEL_PROJECT_ID", "homz-api")
    team = os.environ.get("VERCEL_TEAM_ID")
    if not token:
        print("VERCEL_API_TOKEN not set")
        return 0 if args.best_effort else 1
    failed = 0
    for group in chunks(tags, MAX_TAGS_PER_CALL):
        for attempt in range(3):
            status, text = post(group, token, project, team)
            if status == 200:
                break
            if status == 429:
                time.sleep(2 * (attempt + 1))
                continue
            break
        if status != 200:
            failed += 1
            print(f"!! purge call failed: HTTP {status} {text}")
    print("done" if not failed else f"{failed} call(s) failed (1-day s-maxage is the safety net)")
    return 0 if (not failed or args.best_effort) else 1


if __name__ == "__main__":
    sys.exit(main())
