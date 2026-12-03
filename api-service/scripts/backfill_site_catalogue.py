"""Post-scrape step: store the site's project catalogue (the output of its own normaliser) in `site_projects`
and the sector summary in `site_aggregates`.

    node scripts/build-derived-aggregates.mjs --out <dir>          # in the HomzRealtor repo: runs the site's real TS
    python scripts/backfill_site_catalogue.py --from <dir>                       # DRY RUN
    HOMZ_ALLOW_WRITES=1 python scripts/backfill_site_catalogue.py --from <dir> --apply   # owner only

Why a node step: the catalogue is the result of normalizeProject + dedupe + HARERA + owner overrides + overview
cleaning, all of which live in the site repo and change with its content files. Running the site's own code
makes parity exact by construction; this script only stores the result.

Stored documents
  site_projects  {_id "<city>:<slug>", city, slug, ord, sector_slug, json, gen}     one per catalogue project
                 {_id "<city>:<alias>", city, slug, alias_of, gen}                   one per collapsed duplicate
  site_aggregates {_id "projects:<city>:sectors", data: [SectorSummary...], v, updated_at}
                  {_id "properties:<sale|rent>:other_area_units", data: [{id, slug, title}]}   (other-area.json)
                  {_id "properties:<sale|rent>:society_markets", data: [{slug, name, sale, rent, href}]}  (society-markets.json)
                  {_id "site:rate_rows", data: computeRateRows() output}, {_id "site:sector_bhk_market", data: sectorBhkMarket() output}  (market-derived.json)
                  {_id "developer:<slug>:rentals", data: getDeveloperRentals() output}   (developer-rentals.json; scoped developers only)
                  {_id "projects:<city>:listing_counts", data: {<slug>: [sale, rent, newest updatedAt]}}  (project-counts.json; the projects sitemap)
                  {_id "projects:<city>:meta", data: {count, aliases, generated_at}, v, updated_at}
Same pattern as backfill_site_aggregates.py: dry-run default, `--apply` needs HOMZ_ALLOW_WRITES=1, only documents
whose payload differs are written (idempotent), documents of the same city that are no longer in the catalogue are
deleted on --apply (stale slugs must 404, not serve an old project), nothing else is touched. The write order is
projects first, then the sector summary/meta, then stale removal, so a reader never sees a summary newer than its
projects.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _common import connect_readonly, raw_client, resolve_uri  # noqa: E402

from app.localenv import mask_uri  # noqa: E402
from app.writeguard import add_apply_flag, require_apply_allowed  # noqa: E402

PROJECTS = "site_projects"
AGGREGATES = "site_aggregates"
VERSION = 1
BATCH = 300


def catalogue_docs(data: dict) -> list[dict]:
    """The `site_projects` documents of one catalogue.json (no `gen`: stamped by run())."""
    city = data["city"]
    sector_slug = {s["sector"]: s["slug"] for s in data.get("sectors", [])}
    docs = []
    for i, p in enumerate(data["projects"]):
        docs.append({
            "_id": f"{city}:{p['slug']}", "city": city, "slug": p["slug"], "ord": i,
            "sector_slug": sector_slug.get(p.get("sector")) if p.get("sector") else None,
            "json": json.dumps(p, separators=(",", ":"), ensure_ascii=False),
        })
    for key, canonical in data.get("aliases", []):
        alias = key.split(":", 1)[1] if ":" in key else key
        docs.append({"_id": f"{city}:{alias}", "city": city, "slug": alias, "alias_of": canonical})
    return docs


def run(db, *, raw_db=None, data: dict, apply: bool = False, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    city = data["city"]
    docs = catalogue_docs(data)
    keys = {d["_id"] for d in docs}
    have = {d["_id"]: d for d in db[PROJECTS].find({"city": city}, {"gen": 0}, max_time_ms=120000)}
    changed = [d for d in docs if {k: v for k, v in have.get(d["_id"], {}).items()} != d]
    stale = sorted(set(have) - keys)
    aggs = {
        f"projects:{city}:sectors": data.get("sectors", []),
        **{f"properties:{side}:other_area_units": v for side, v in (data.get("other_area") or {}).items()},
        **{f"properties:{side}:society_markets": v for side, v in (data.get("society_markets") or {}).items()},
        **{f"developer:{slug}:rentals": v for slug, v in (data.get("developer_rentals") or {}).items()},
        **{f"site:{name}": v for name, v in (data.get("market_tables") or {}).items()},
        **({f"projects:{city}:listing_counts": data["project_counts"]} if data.get("project_counts") else {}),
        f"projects:{city}:meta": {"count": len(data["projects"]), "aliases": len(data.get("aliases", []))},
    }
    agg_docs = [{"_id": k, "data": v, "v": VERSION, "updated_at": now} for k, v in aggs.items()]
    agg_changed = []
    for d in agg_docs:
        old = db[AGGREGATES].find_one({"_id": d["_id"]})
        strip = lambda x: json.dumps({k: v for k, v in (x or {}).items() if k != "updated_at"}, sort_keys=True, default=str)  # noqa: E731
        # meta.generated_at changes on every build by nature; the sector list is what must be stored when it differs
        if old is None or strip(old) != strip(d):
            agg_changed.append(d)
    if apply:
        from pymongo import DeleteMany, ReplaceOne

        gen = now.isoformat()
        for i in range(0, len(changed), BATCH):
            raw_db[PROJECTS].bulk_write([ReplaceOne({"_id": d["_id"]}, {**d, "gen": gen}, upsert=True) for d in changed[i : i + BATCH]], ordered=False)
        if agg_changed:
            raw_db[AGGREGATES].bulk_write([ReplaceOne({"_id": d["_id"]}, d, upsert=True) for d in agg_changed], ordered=False)
        for i in range(0, len(stale), BATCH):
            raw_db[PROJECTS].bulk_write([DeleteMany({"_id": {"$in": stale[i : i + BATCH]}})], ordered=False)
    return {"city": city, "projects": len(data["projects"]), "aliases": len(data.get("aliases", [])), "to_write": len(changed),
            "stale_to_delete": len(stale), "aggregates_to_write": len(agg_changed),
            "bytes": sum(len(d.get("json", "")) for d in docs)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uri")
    ap.add_argument("--database")
    ap.add_argument("--from", dest="src", required=True, help="directory holding catalogue.json (scripts/build-derived-aggregates.mjs)")
    add_apply_flag(ap)
    args = ap.parse_args()
    apply = require_apply_allowed(args)
    data = json.loads((Path(args.src) / "catalogue.json").read_text(encoding="utf8"))
    for key, name in (("other_area", "other-area.json"), ("society_markets", "society-markets.json")):
        f = Path(args.src) / name
        if f.is_file():
            data[key] = {k: v for k, v in json.loads(f.read_text(encoding="utf8")).items() if k in ("sale", "rent")}
    f = Path(args.src) / "market-derived.json"
    if f.is_file():
        data["market_tables"] = {k: v for k, v in json.loads(f.read_text(encoding="utf8")).items() if k in ("rate_rows", "sector_bhk_market")}
    f = Path(args.src) / "project-counts.json"
    if f.is_file():
        data["project_counts"] = json.loads(f.read_text(encoding="utf8")).get("counts", {})
    f = Path(args.src) / "developer-rentals.json"
    if f.is_file():
        data["developer_rentals"] = json.loads(f.read_text(encoding="utf8")).get("rentals", {})
    if not data.get("projects"):
        print("!! catalogue.json has no projects: refusing (an empty build must not wipe the stored catalogue)")
        return 1
    uri = resolve_uri(args.uri)
    dbname = args.database or os.environ.get("HOMZ_MONGODB_DATABASE", "homz")
    ro, error = connect_readonly(uri)
    print(f"== backfill_site_catalogue [{'APPLY' if apply else 'DRY RUN (no writes)'}] db={dbname} uri={mask_uri(uri)}")
    if ro is None:
        print(f"!! cannot connect: {error}")
        return 1
    raw_db = raw_client(uri)[dbname] if apply else None
    print(" ", run(ro[dbname], raw_db=raw_db, data=data, apply=apply))
    return 0


if __name__ == "__main__":
    sys.exit(main())
