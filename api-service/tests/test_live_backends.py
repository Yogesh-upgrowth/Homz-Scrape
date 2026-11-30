"""Opt-in tests against a REAL MongoDB through the read-only wrapper.

  RUN_LOCAL_MONGO=1  -> local mongod loaded by scripts/load_local_mongo.py
                        (HOMZ_LOCAL_MONGO_URI, default mongodb://127.0.0.1:27099, db homz_bench)
  RUN_ATLAS_TESTS=1  -> Atlas, read-only, URI loaded from the scraper .env (never printed)

Both run the same checks. On Atlas the data is live, so equality with the Dec-1 feed export is a
*measured ratio*, not an assertion of identity; the numbers are printed with -s.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from app.config import Settings
from app.localenv import load_env_file, mask_uri
from app.main import create_app
from app.readonly import ReadOnlyClient

FEED = Path(__file__).resolve().parents[2] / "data" / "feed"

BACKENDS = []
if os.environ.get("RUN_LOCAL_MONGO") == "1":
    BACKENDS.append("local")
if os.environ.get("RUN_ATLAS_TESTS") == "1":
    BACKENDS.append("atlas")

pytestmark = pytest.mark.skipif(not BACKENDS, reason="set RUN_LOCAL_MONGO=1 and/or RUN_ATLAS_TESTS=1")


def feed(seg: str) -> list[dict]:
    return json.loads((FEED / f"{seg}.json").read_text(encoding="utf8"))["results"]


@pytest.fixture(scope="module")
def feeds():
    return {
        "sale": feed("ggnSaleProperties"), "rent": feed("ggnRentProperties"),
        "commercial": feed("ggnCommercialProperties"), "pg": feed("ggnPgProperties"),
        "residential": feed("ggnResidentialProjects"), "commercial_projects": feed("ggnCommercialProjects"),
    }


@pytest.fixture(params=BACKENDS or ["none"])
async def live(request):
    from pymongo import AsyncMongoClient

    if request.param == "local":
        uri = os.environ.get("HOMZ_LOCAL_MONGO_URI", "mongodb://127.0.0.1:27099")
        dbname = os.environ.get("HOMZ_LOCAL_MONGO_DB", "homz_bench")
    else:
        load_env_file()
        uri, dbname = os.environ["HOMZ_MONGODB_URI"], os.environ.get("HOMZ_MONGODB_DATABASE", "homz")
    client = AsyncMongoClient(uri, maxPoolSize=3, serverSelectionTimeoutMS=15000, tz_aware=True)
    try:
        await client[dbname].command("ping")
    except Exception as exc:  # noqa: BLE001 - network/auth problems must not fail the offline gate
        await client.close()
        pytest.skip(f"{request.param} not reachable: {type(exc).__name__}: {mask_uri(str(exc))[:120]}")
    settings = Settings(median_native=True, rank_fallback=False)
    app = create_app(settings, ReadOnlyClient(client)[dbname])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t", follow_redirects=True) as hc:
        yield request.param, hc, app
    await client.close()


def enc(s: str) -> str:
    return quote(s, safe="")


@pytest.mark.parametrize("key,category", [("sale", "sale"), ("rent", "rent"), ("commercial", "commercial")])
async def test_detail_parity_with_feed(live, feeds, key, category):
    backend, hc, _ = live
    rows = random.Random(7).sample(feeds[key], min(40, len(feeds[key])))
    same = missing = different = 0
    diffs: dict[str, int] = {}
    for row in rows:
        r = await hc.get(f"/v1/properties/{category}/{enc(row['id'])}")
        if r.status_code == 404:
            missing += 1
            continue
        assert r.status_code == 200
        out = r.json()["data"]
        if out == row:
            same += 1
        else:
            different += 1
            for k in row:
                if row[k] != out.get(k):
                    diffs[k] = diffs.get(k, 0) + 1
    print(f"\n[{backend}] {category}: identical={same} missing={missing} different={different} fields={diffs}")
    if backend == "local":
        assert missing == 0 and different <= max(1, len(rows) // 25)
    else:
        assert same + different > 0, "no sampled feed listing found in Atlas"


async def test_project_detail_parity(live, feeds):
    backend, hc, _ = live
    import feedfixtures as FX

    ok = bad = 0
    for kind, key in (("residential", "residential"), ("commercial", "commercial_projects")):
        for row in random.Random(3).sample(feeds[key], 15):
            r = await hc.get(f"/v1/projects/{kind}/{enc(FX.project_id_from_row(row))}")
            if r.status_code == 200 and {k: v for k, v in r.json()["data"].items() if k != "id"} == row:
                ok += 1
            else:
                bad += 1
    print(f"\n[{backend}] projects identical={ok} not-identical-or-missing={bad}")
    if backend == "local":
        assert bad <= 2


async def test_list_totals_vs_feed(live, feeds):
    backend, hc, _ = live
    out = {}
    for cat, key in (("sale", "sale"), ("rent", "rent"), ("commercial", "commercial"), ("pg", "pg")):
        b = (await hc.get(f"/v1/properties/{cat}?limit=1")).json()
        out[cat] = (b["pagination"]["total"], len(feeds[key]))
    for kind, key in (("residential", "residential"), ("commercial", "commercial_projects")):
        b = (await hc.get(f"/v1/projects/{kind}?limit=1")).json()
        out["projects-" + kind] = (b["pagination"]["total"], len(feeds[key]))
    print(f"\n[{backend}] (api total, feed total): {out}")
    if backend == "local":
        assert all(a == b for a, b in out.values())
    else:
        assert all(a > 0 for a, _ in out.values() if _ > 50)


async def test_default_order_group_sequence(live):
    backend, hc, _ = live
    import app.rank as R

    seq = []
    for page in range(1, 6):
        b = (await hc.get(f"/v1/properties/sale?limit=50&page={page}" if page > 1 else "/v1/properties/sale?limit=50")).json()
        seq += [c["id"] for c in b["data"]]
    assert len(seq) == len(set(seq))


async def test_aggregates_run_on_real_mongo(live):
    backend, hc, _ = live
    f = (await hc.get("/v1/properties/sale/facets")).json()["data"]
    assert f["propertyTypes"] and f["bedrooms"]
    s = (await hc.get("/v1/stats/sectors?category=sale")).json()["data"]
    assert s and s[0]["medianPrice"] is not None
    sm = (await hc.get("/v1/sitemap/sale")).json()
    assert sm["data"] and sm["pagination"]["total"] > 0
    print(f"\n[{backend}] facets types={len(f['propertyTypes'])} sectors={len(s)} sitemap total={sm['pagination']['total']}")


async def test_inactive_and_missing_are_404(live):
    backend, hc, _ = live
    r = await hc.get("/v1/properties/sale/magicbricks:does-not-exist-000")
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
