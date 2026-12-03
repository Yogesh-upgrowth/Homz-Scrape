"""Plan (and optionally create) the compound indexes from app/indexes.py.

    python scripts/ensure_indexes.py            # DRY RUN: inspect + print the plan
    python scripts/ensure_indexes.py --explain  # also explain() the API queries (read-only)
    HOMZ_ALLOW_WRITES=1 python scripts/ensure_indexes.py --apply   # owner only, after approval

Dry run reads index definitions with `$indexStats` (an allowed aggregate) through the
read-only wrapper; nothing is created. `--apply` is the ONLY write path, is refused
without HOMZ_ALLOW_WRITES=1, and uses background-safe createIndexes.
"""

from __future__ import annotations

import argparse
import sys

sys.path.insert(0, __import__("os").path.dirname(__file__))
from _common import connect_readonly, raw_client, resolve_uri  # noqa: E402

from app.indexes import INDEXES  # noqa: E402
from app.localenv import mask_uri  # noqa: E402
from app.writeguard import add_apply_flag, require_apply_allowed  # noqa: E402


def existing_indexes(db, collection: str) -> dict[str, dict]:
    rows = list(db[collection].aggregate([{"$indexStats": {}}], maxTimeMS=20000))
    return {r["name"]: r["key"] for r in rows}


def plan(db) -> list[dict]:
    out = []
    cache: dict[str, dict] = {}
    for coll, name, key, why in INDEXES:
        have = cache.setdefault(coll, existing_indexes(db, coll)) if db is not None else {}
        spec = dict(key)
        status = "exists" if name in have and dict(have[name]) == spec else ("conflict" if name in have else "create")
        out.append({"collection": coll, "name": name, "key": key, "why": why, "status": status})
    return out


def apply_plan(client, database: str, items: list[dict]) -> list[str]:
    """Create missing indexes. `client` is a RAW pymongo client (this is the write path)."""
    from pymongo import IndexModel

    done = []
    by_coll: dict[str, list[IndexModel]] = {}
    for it in items:
        if it["status"] == "create":
            by_coll.setdefault(it["collection"], []).append(IndexModel(it["key"], name=it["name"]))
    for coll, models in by_coll.items():
        client[database][coll].create_indexes(models)
        done += [m.document["name"] for m in models]
    return done


def explain_queries(db) -> list[dict]:
    from app.catalog import (
        PROJECT_CARD_PROJECTION, PROPERTY_CARD_PROJECTION, RANK_SORT, project_filter, property_filter, property_sort,
    )
    from app.config import Settings
    from app.params import ListQuery

    s = Settings.from_env()
    cases = []
    for cat in ("sale", "rent", "commercial"):
        for label, q in (
            ("default", ListQuery()), ("bedrooms=3", ListQuery(bedrooms="3")), ("type=apartment", ListQuery(type="apartment")),
            ("sector", ListQuery(sector="Sector 82")), ("price range", ListQuery(min_price=1_000_000, max_price=50_000_000)),
            ("sort price_asc", ListQuery(sort="price_asc")), ("sort newest", ListQuery(sort="newest")),
            ("page 40", ListQuery(page=40)),
        ):
            cases.append((f"properties/{cat} {label}", "properties", property_filter(cat, q, s), PROPERTY_CARD_PROJECTION,
                          property_sort(cat, q), (q.page - 1) * q.limit, q.limit))
    for kind in ("residential", "commercial"):
        cases.append((f"projects/{kind} default", "projects", project_filter(kind, ListQuery(), s), PROJECT_CARD_PROJECTION, RANK_SORT, 0, 20))
        cases.append((f"projects/{kind} status", "projects", project_filter(kind, ListQuery(status="ready_to_move"), s),
                      PROJECT_CARD_PROJECTION, RANK_SORT, 0, 20))
    out = []
    for label, coll, flt, proj, sort, skip, limit in cases:
        cur = db[coll].find(flt, proj, max_time_ms=20000).sort(sort).skip(skip).limit(limit)
        plan_ = cur.explain()
        out.append({"query": label, **summarise(plan_)})
    return out


def _walk(node, acc):
    if isinstance(node, dict):
        if "stage" in node:
            acc.append(node["stage"])
        if "indexName" in node:
            acc.append("idx:" + node["indexName"])
        for v in node.values():
            _walk(v, acc)
    elif isinstance(node, list):
        for v in node:
            _walk(v, acc)


def summarise(explain: dict) -> dict:
    winning = explain.get("queryPlanner", {}).get("winningPlan", {})
    stages: list[str] = []
    _walk(winning, stages)
    stats = explain.get("executionStats", {})
    return {
        "stages": [s for s in stages if not s.startswith("idx:")],
        "index": next((s[4:] for s in stages if s.startswith("idx:")), None),
        "collscan": "COLLSCAN" in stages,
        "in_memory_sort": "SORT" in stages,
        "ixscan": "IXSCAN" in stages,
        "keys_examined": stats.get("totalKeysExamined"),
        "docs_examined": stats.get("totalDocsExamined"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--uri")
    ap.add_argument("--database", default=None)
    ap.add_argument("--explain", action="store_true")
    add_apply_flag(ap)
    args = ap.parse_args()
    apply = require_apply_allowed(args)

    uri = resolve_uri(args.uri)
    import os

    dbname = args.database or os.environ.get("HOMZ_MONGODB_DATABASE", "homz")
    ro, error = connect_readonly(uri)
    mode = "APPLY" if apply else "DRY RUN (no writes)"
    print(f"== ensure_indexes [{mode}] db={dbname} uri={mask_uri(uri)}")
    if ro is None:
        print(f"!! cannot inspect the database: {error}")
        items = plan(None)
    else:
        items = plan(ro[dbname])
    for it in items:
        keys = ", ".join(f"{k}:{d}" for k, d in it["key"])
        print(f"  [{it['status'] if ro is not None else 'unknown':8}] {it['collection']}.{it['name']}  {{{keys}}}  -- {it['why']}")
    if args.explain and ro is not None:
        print("\n== explain() of the API queries (read-only)")
        for r in explain_queries(ro[dbname]):
            flag = "COLLSCAN" if r["collscan"] else ("IXSCAN+in-memory SORT" if r["in_memory_sort"] else "IXSCAN")
            print(f"  {r['query']:34} {flag:22} index={r['index']} keys={r['keys_examined']} docs={r['docs_examined']}")
    if apply and ro is not None:
        done = apply_plan(raw_client(uri), dbname, items)
        print(f"created {len(done)} index(es): {done}")
    elif apply:
        print("cannot apply: not connected")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
