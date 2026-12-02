"""Spec 5.1 guardrails: maxTimeMS everywhere, concurrency cap, bounded waiting, projections, is_active."""

import asyncio
from urllib.parse import quote

import httpx
import pytest

from app.config import Settings
from app.params import canonical_query, parse_property_query


def exercise(c, sample):
    pid = quote(sample["sale"][0]["id"], safe="")
    prj = quote(sample["residential"][0]["id"] if "id" in sample["residential"][0] else "squareyards:1", safe="")
    for url in (
        f"/v1/properties/sale/{pid}", "/v1/properties/sale?limit=5", "/v1/properties/rent?bedrooms=2",
        "/v1/properties/sale/facets", "/v1/stats/sectors", "/v1/sitemap/sale", "/v1/projects/residential",
        f"/v1/projects/residential/{prj}", "/v1/sitemap/project-commercial", "/v1/health?deep=1",
    ):
        c.get(url)


def test_every_query_has_max_time_ms(make_client, sample):
    c, adb, raw, app = make_client()
    exercise(c, sample)
    queries = [x for x in adb.calls if x["op"] in {"find", "find_one", "count_documents", "aggregate"}]
    assert len(queries) > 15
    for q in queries:
        kw = q["kwargs"]
        assert kw.get("max_time_ms") or kw.get("maxTimeMS"), q
        assert (kw.get("max_time_ms") or kw.get("maxTimeMS")) <= 4000


def _active_ok(flt):
    """Properties need is_active True; projects accept a missing flag too ({"$ne": False}, legacy documents)."""
    v = flt.get("is_active")
    return v is True or v == {"$ne": False}


def test_every_query_has_projection_and_is_active(make_client, sample):
    c, adb, raw, app = make_client()
    exercise(c, sample)
    for q in adb.calls:
        if q["op"] in {"find", "find_one"}:
            if q["filter"] in ({"is_active": True, "display_rank": {"$gt": 0}},
                               {"is_active": {"$ne": False}, "display_rank": {"$gt": 0}}):  # rank probe
                assert q["projection"] == {"_id": 1}
                continue
            assert q["projection"], q
            assert _active_ok(q["filter"]), q
        elif q["op"] == "count_documents":
            assert _active_ok(q["filter"]), q
        elif q["op"] == "aggregate":
            assert _active_ok(q["pipeline"][0]["$match"]), q


def test_no_write_or_unlisted_method_is_ever_called(make_client, sample):
    c, adb, raw, app = make_client()
    exercise(c, sample)
    assert {x["op"] for x in adb.calls} <= {"find", "find_one", "count_documents", "aggregate", "command"}


def test_no_query_fetches_whole_documents(make_client, sample):
    c, adb, raw, app = make_client()
    exercise(c, sample)
    for q in adb.calls:
        if q["op"] == "find":
            assert q["projection"] and "raw" not in q["projection"]


@pytest.mark.asyncio
async def test_concurrency_cap_holds_under_a_burst(make_client, sample):
    c, adb, raw, app = make_client(delay=0.02, max_concurrent_queries=3, semaphore_wait_s=10)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as hc:
        urls = [f"/v1/properties/sale?bedrooms={i % 6}&limit={5 + i % 40}" for i in range(60)]
        res = await asyncio.gather(*(hc.get(u, follow_redirects=True) for u in urls))
    assert all(r.status_code == 200 for r in res)
    gw = app.state.catalog().gw
    assert gw.peak_in_flight <= 3
    assert gw.queries >= 60  # real work happened


@pytest.mark.asyncio
async def test_busy_fails_fast_with_503_and_retry_after(make_client):
    c, adb, raw, app = make_client(delay=0.4, max_concurrent_queries=1, semaphore_wait_s=0.05)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as hc:
        res = await asyncio.gather(*(hc.get(f"/v1/properties/sale?bedrooms={i}", follow_redirects=True) for i in range(1, 9)))
    codes = sorted(r.status_code for r in res)
    assert 503 in codes and 200 in codes
    busy = [r for r in res if r.status_code == 503][0]
    assert busy.json()["error"]["code"] == "BUSY"
    assert busy.headers["retry-after"] and busy.headers["cache-control"] == "no-store"
    assert app.state.catalog().gw.rejected_busy >= 1
    assert app.state.catalog().gw.peak_in_flight == 1


def test_driver_timeout_maps_to_503(make_client, sample, monkeypatch):
    c, adb, raw, app = make_client()

    class ExecutionTimeout(Exception):
        pass

    async def boom(*a, **k):
        raise ExecutionTimeout("operation exceeded time limit")

    gw = app.state.catalog().gw
    monkeypatch.setattr(type(gw), "find_one", lambda self, *a, **k: gw._guard(boom))
    r = c.get("/v1/properties/sale/magicbricks:1")
    assert r.status_code == 503 and r.json()["error"]["code"] == "QUERY_TIMEOUT"
    assert r.headers["cache-control"] == "no-store"


def test_defaults_match_spec():
    s = Settings()
    assert s.max_pool_size == 5 and s.max_page_size == 50
    assert s.max_time_ms <= 5000 and s.server_selection_timeout_ms <= 5000
    assert s.cache_control == "s-maxage=86400, stale-while-revalidate=604800"


def test_canonical_query_is_idempotent_and_order_independent():
    s = Settings()
    a = canonical_query({"type": "Apartment", "bedrooms": "3", "sector": "Sector-82A", "page": "1"}, s)
    b = canonical_query({"sector": "82a", "bedrooms": "3", "type": "apartment"}, s)
    assert a == b == "bedrooms=3&sector=82a&type=apartment"
    again = canonical_query(dict(p.split("=") for p in a.split("&")), s)
    assert again == a


def test_sector_normalisation():
    s = Settings()
    assert parse_property_query({"sector": "82a"}, s).sector == "Sector 82A"
    assert parse_property_query({"sector": "Sector 5"}, s).sector == "Sector 5"
    with pytest.raises(Exception):
        parse_property_query({"sector": "'; drop"}, s)
