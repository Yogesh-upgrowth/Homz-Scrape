import json
from urllib.parse import quote

import pytest

import feedfixtures as FX

CACHE = "s-maxage=86400, stale-while-revalidate=604800"


def enc(s):
    return quote(s, safe="")


# ------------------------------------------------------------------ detail
@pytest.mark.parametrize("category,key", [("sale", "sale"), ("rent", "rent"), ("commercial", "commercial"), ("pg", "pg")])
def test_property_detail_equals_feed_row(client, sample, category, key):
    row = sample[key][0]
    r = client.get(f"/v1/properties/{category}/{enc(row['id'])}")
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"] == row
    assert r.headers["cache-control"] == CACHE
    tags = r.headers["vercel-cache-tag"].split(",")
    assert f"properties:{category}" in tags and f"property:{row['id']}" in tags


def test_colon_id_works_raw_and_encoded(client, sample):
    pid = sample["commercial"][0]["id"]
    assert pid.count(":") >= 1
    assert client.get(f"/v1/properties/commercial/{pid}").status_code == 200
    assert client.get(f"/v1/properties/commercial/{enc(pid)}").status_code == 200


def test_project_detail(client, sample):
    row = sample["residential"][0]
    pid = FX.project_id_from_row(row)
    r = client.get(f"/v1/projects/residential/{enc(pid)}")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["id"] == pid
    assert {k: v for k, v in data.items() if k != "id"} == row
    assert "project:" + pid in r.headers["vercel-cache-tag"]


def test_project_wrong_kind_is_404(client, sample):
    pid = FX.project_id_from_row(sample["residential"][0])
    assert client.get(f"/v1/projects/commercial/{enc(pid)}").status_code == 404


def test_wrong_category_is_404(client, sample):
    rent_id = sample["rent"][0]["id"]
    assert client.get(f"/v1/properties/sale/{enc(rent_id)}").status_code == 404


def test_missing_is_404_with_envelope(client):
    r = client.get("/v1/properties/sale/magicbricks:doesnotexist")
    assert r.status_code == 404
    assert r.json() == {"success": False, "error": {"code": "NOT_FOUND", "message": "Property not found"}}
    assert "s-maxage=86400" not in r.headers["cache-control"]


@pytest.mark.parametrize("bad", ["a b", "x" * 200, "id;drop", "$where", ".hidden", "a/../b"])
def test_invalid_id_is_400_or_404(client, bad):
    r = client.get(f"/v1/properties/sale/{enc(bad)}")
    assert r.status_code in (400, 404)
    assert r.json()["success"] is False


def test_inactive_listing_is_404(make_client, sample):
    c, adb, raw, app = make_client()
    pid = sample["sale"][0]["id"]
    assert c.get(f"/v1/properties/sale/{enc(pid)}").status_code == 200
    raw["properties"].update_one({"_id": pid}, {"$set": {"is_active": False}})
    r = c.get(f"/v1/properties/sale/{enc(pid)}")
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"


def test_legacy_project_without_is_active_is_served_but_false_is_404(make_client, sample):
    """Legacy SquareYards projects have no is_active key; the feed treats them as active, so must the API."""
    c, adb, raw, app = make_client()
    pid = FX.project_id_from_row(sample["residential"][0])
    raw["projects"].update_one({"_id": pid}, {"$unset": {"is_active": ""}})
    assert c.get(f"/v1/projects/residential/{enc(pid)}").status_code == 200
    n = c.get("/v1/projects/residential?limit=50").json()["pagination"]["total"]
    assert n == len(sample["residential"])
    raw["projects"].update_one({"_id": pid}, {"$set": {"is_active": False}})
    assert c.get(f"/v1/projects/residential/{enc(pid)}").status_code == 404


def test_unknown_category_and_kind(client):
    assert client.get("/v1/properties/land/x").status_code == 404
    assert client.get("/v1/properties/land").status_code == 404
    assert client.get("/v1/projects/mixed/x").status_code == 404
    assert client.get("/v1/nope").json()["error"]["code"] == "NOT_FOUND"


def test_non_published_city_is_404(make_client, sample):
    c, adb, raw, app = make_client()
    pid = sample["sale"][0]["id"]
    raw["properties"].update_one({"_id": pid}, {"$set": {"city": "noida"}})
    assert c.get(f"/v1/properties/sale/{enc(pid)}").status_code == 404


def test_post_not_allowed(client):
    r = client.post("/v1/properties/sale/x")
    assert r.status_code == 405 and r.json()["success"] is False


# ------------------------------------------------------------------ lists
def test_list_envelope_pagination_and_cards(client, sample):
    r = client.get("/v1/properties/sale?limit=10")
    body = r.json()
    assert r.status_code == 200 and body["success"]
    assert len(body["data"]) == 10
    assert body["pagination"] == {"page": 1, "limit": 10, "total": len(sample["sale"]), "hasNextPage": True}
    assert set(body["data"][0]) == {
        "id", "title", "price", "priceValue", "rentMonthly", "location", "bedrooms",
        "propertyType", "areaValue", "image", "reraStatus",
    }
    assert r.headers["cache-control"] == CACHE
    assert r.headers["x-homz-rank-source"] == "stored"
    assert r.headers["vercel-cache-tag"] == "homz-api,properties:sale"


def test_list_card_matches_feed_row(client, sample):
    cards = client.get("/v1/properties/rent?limit=50").json()["data"]
    by_id = {r["id"]: r for r in sample["rent"]}
    for c in cards:
        row = by_id[c["id"]]
        assert c["title"] == row["title"] and c["price"] == row["price"] and c["location"] == row["location"]
        assert c["priceValue"] == row["priceValue"] and c["rentMonthly"] == row["rentMonthly"]
        assert c["image"] == (row["images"][0] if row["images"] else None)


def test_list_default_order_is_site_order(client, sample):
    import app.rank as R

    allrows = []
    for page in (1, 2):
        allrows += client.get(f"/v1/properties/sale?limit=50&page={page}").json()["data"]
    by_id = {r["id"]: r for r in sample["sale"]}
    got = [R.site_order_key(by_id[c["id"]]) for c in allrows]
    assert got == sorted(got)


def test_pagination_walk_covers_all_without_duplicates(client, sample):
    seen, page = [], 1
    while True:
        b = client.get(f"/v1/properties/sale?limit=7&page={page}").json()
        seen += [c["id"] for c in b["data"]]
        if not b["pagination"]["hasNextPage"]:
            break
        page += 1
    assert len(seen) == len(set(seen)) == len(sample["sale"])


def test_beyond_last_page_is_empty_not_error(client):
    b = client.get("/v1/properties/sale?page=500").json()
    assert b["data"] == [] and b["pagination"]["hasNextPage"] is False and b["success"]


def test_limit_cap_and_validation(client):
    assert client.get("/v1/properties/sale?limit=51").status_code == 400
    assert client.get("/v1/properties/sale?limit=0").status_code == 400
    assert client.get("/v1/properties/sale?limit=abc").status_code == 400
    assert client.get("/v1/properties/sale?page=0").status_code == 400
    assert client.get("/v1/properties/sale?page=999999&limit=50").status_code == 400
    assert len(client.get("/v1/properties/sale?limit=50").json()["data"]) == 50


def test_filter_allow_list(client):
    r = client.get("/v1/properties/sale?foo=1")
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_PARAMETER"
    assert client.get("/v1/properties/sale?$where=1").status_code == 400
    assert client.get("/v1/properties/sale?type=spaceship").status_code == 400
    assert client.get("/v1/properties/sale?sort=random").status_code == 400
    assert client.get("/v1/properties/sale?bedrooms=abc").status_code == 400
    assert client.get("/v1/properties/sale?minPrice=10&maxPrice=5").status_code == 400
    assert client.get("/v1/properties/sale?city=atlantis").status_code == 400


def test_filters_work(client, sample):
    rows = sample["sale"]
    beds3 = [r for r in rows if r["bedrooms"] == 3]
    b = client.get("/v1/properties/sale?bedrooms=3&limit=50").json()
    assert b["pagination"]["total"] == len(beds3)
    assert all(c["bedrooms"] == 3 for c in b["data"])
    b4 = client.get("/v1/properties/sale?bedrooms=4%2B&limit=50").json()
    assert b4["pagination"]["total"] == len([r for r in rows if isinstance(r["bedrooms"], int) and r["bedrooms"] >= 4])
    typ = rows[0]["propertyType"]
    bt = client.get(f"/v1/properties/sale?type={typ}&limit=50").json()
    assert bt["pagination"]["total"] == len([r for r in rows if r["propertyType"] == typ])
    lo, hi = 10_000_000, 30_000_000
    bp = client.get(f"/v1/properties/sale?minPrice={lo}&maxPrice={hi}&limit=50").json()
    assert bp["pagination"]["total"] == len([r for r in rows if r["priceValue"] is not None and lo <= r["priceValue"] <= hi])


def test_sorting(client):
    a = client.get("/v1/properties/sale?sort=price_asc&limit=50").json()["data"]
    vals = [c["priceValue"] for c in a if c["priceValue"] is not None]
    assert vals == sorted(vals)
    d = client.get("/v1/properties/sale?sort=price_desc&limit=50").json()["data"]
    vals = [c["priceValue"] for c in d if c["priceValue"] is not None]
    assert vals == sorted(vals, reverse=True)
    rent = client.get("/v1/properties/rent?sort=price_asc&limit=50").json()["data"]
    rv = [c["rentMonthly"] for c in rent if c["rentMonthly"] is not None]
    assert rv == sorted(rv)


def test_empty_result_set(client):
    b = client.get("/v1/properties/sale?bedrooms=9").json()
    assert b["success"] and b["data"] == [] and b["pagination"]["total"] == 0


def test_unpublished_city_filter_is_empty(client):
    b = client.get("/v1/properties/sale?city=noida").json()
    assert b["data"] == [] and b["pagination"]["total"] == 0


def test_query_normalisation_redirects_to_one_cache_key(client):
    r = client.get("/v1/properties/sale?limit=20&page=1&type=Apartment&bedrooms=3", follow_redirects=False)
    assert r.status_code == 308
    assert r.headers["location"] == "/v1/properties/sale?bedrooms=3&type=apartment"
    assert client.get("/v1/properties/sale?bedrooms=3&type=apartment").status_code == 200
    assert client.get("/v1/properties/sale?sort=rank", follow_redirects=False).headers["location"] == "/v1/properties/sale"


def test_list_requires_rank_unless_fallback(make_client):
    c, *_ = make_client(with_rank=False)
    r = c.get("/v1/properties/sale")
    assert r.status_code == 503 and r.json()["error"]["code"] == "RANK_NOT_READY"
    assert r.headers["cache-control"] == "no-store"


def test_fallback_computes_order_and_flags_it(make_client):
    c, *_ = make_client(with_rank=False, rank_fallback=True)
    r = c.get("/v1/properties/sale?limit=50")
    assert r.status_code == 200
    assert r.headers["x-homz-rank-source"] == "computed-fallback"
    stored, *_ = make_client(with_rank=True)
    assert [x["id"] for x in r.json()["data"]] == [x["id"] for x in stored.get("/v1/properties/sale?limit=50").json()["data"]]


def test_project_list_and_kinds(client, sample):
    res = client.get("/v1/projects/residential?limit=50").json()
    com = client.get("/v1/projects/commercial?limit=50").json()
    assert res["pagination"]["total"] == len(sample["residential"])
    assert com["pagination"]["total"] == len(sample["commercial_projects"])
    assert {"id", "projectTitle", "price", "location", "BHKType", "image", "reraStatus"} <= set(res["data"][0])
    assert client.get("/v1/projects/residential?status=ready_to_move").status_code == 200
    assert client.get("/v1/projects/residential?bedrooms=3").status_code == 400


# ------------------------------------------------------------------ aggregates
def test_facets(client, sample):
    d = client.get("/v1/properties/sale/facets").json()["data"]
    types = {t["value"]: t["count"] for t in d["propertyTypes"]}
    exp = {}
    for r in sample["sale"]:
        exp[r["propertyType"]] = exp.get(r["propertyType"], 0) + 1
    assert types == exp
    assert d["bedrooms"] == sorted({r["bedrooms"] for r in sample["sale"] if isinstance(r["bedrooms"], int) and r["bedrooms"] > 0})
    counts = [t["count"] for t in d["propertyTypes"]]
    assert counts == sorted(counts, reverse=True)


def test_sector_stats(client):
    r = client.get("/v1/stats/sectors?category=sale")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data and all({"sector", "count", "medianPrice"} <= set(s) for s in data)
    assert r.headers["cache-control"] == CACHE


def test_sitemap(client, sample):
    r = client.get("/v1/sitemap/sale")
    b = r.json()
    assert r.status_code == 200 and b["pagination"]["total"] == len(sample["sale"])
    assert set(b["data"][0]) == {"id", "title", "updatedAt"}
    assert client.get("/v1/sitemap/project-residential").json()["pagination"]["total"] == len(sample["residential"])
    assert client.get("/v1/sitemap/nope").status_code == 404
    assert client.get("/v1/sitemap/sale?page=0").status_code == 400


def test_sitemap_pages_and_active_only(make_client, sample):
    c, adb, raw, app = make_client(sitemap_page_size=10)
    ids = set()
    page = 1
    while True:
        b = c.get(f"/v1/sitemap/sale?page={page}").json()
        ids |= {i["id"] for i in b["data"]}
        if not b["pagination"]["hasNextPage"]:
            break
        page += 1
    assert len(ids) == len(sample["sale"])
    raw["properties"].update_one({"_id": sample["sale"][0]["id"]}, {"$set": {"is_active": False}})
    assert c.get("/v1/sitemap/sale?page=1").json()["pagination"]["total"] == len(sample["sale"]) - 1


def test_health_not_cached(client):
    r = client.get("/v1/health")
    assert r.json() == {"success": True, "data": {"status": "ok"}}
    assert r.headers["cache-control"] == "no-store"


def test_aggregate_endpoints_reject_unknown_params(client):
    assert client.get("/v1/properties/sale/facets?foo=1").status_code == 400
    assert client.get("/v1/stats/sectors?foo=1").status_code == 400
    assert client.get("/v1/sitemap/sale?foo=1").status_code == 400
    assert client.get("/v1/stats/sectors?category=rent&city=gurgaon").status_code == 200


def _walk_export(client, path, limit):
    got, page = [], 1
    while True:
        body = client.get(f"{path}?page={page}&limit={limit}").json()
        assert body["success"]
        got += body["data"]
        if not body["pagination"]["hasNextPage"]:
            return got, body["pagination"]["total"]
        page += 1


def test_export_without_snapshot_is_complete_verbatim_and_stable(client, sample):
    got, total = _walk_export(client, "/v1/properties/sale/export", 40)
    assert total == len(sample["sale"]) == len(got)
    by_id = {r["id"]: r for r in sample["sale"]}
    assert all(row == by_id[row["id"]] for row in got)  # the feed row verbatim, all fields
    assert [r["id"] for r in got] == sorted(r["id"] for r in got)  # no snapshot: stable _id order


def test_export_follows_the_feed_position_snapshot_then_new_rows(make_client, sample):
    client, adb, raw, app = make_client()
    rows = sample["sale"]
    docs = {d["_id"]: d for d in raw["properties"].find()}
    snap_ids = [r["id"] for r in rows][: len(rows) - 5]
    for pos, rid in enumerate(reversed(snap_ids)):  # a feed order unlike any other order
        raw["properties"].update_one({"_id": rid}, {"$set": {"feed_pos": pos}})
    got, total = _walk_export(client, "/v1/properties/sale/export", 7)  # pages straddle the boundary
    assert total == len(rows) and len({r["id"] for r in got}) == len(rows)
    assert [r["id"] for r in got[: len(snap_ids)]] == list(reversed(snap_ids))  # snapshot rows by position
    assert [r["id"] for r in got[len(snap_ids):]] == sorted(r["id"] for r in got[len(snap_ids):])  # new rows after, by _id
    assert docs  # (sanity: fixture populated)


def test_export_projects_and_validation(client, sample):
    body = client.get("/v1/projects/residential/export?limit=200").json()
    assert body["success"] and len(body["data"]) == len(sample["residential"]) and "id" in body["data"][0]
    assert client.get("/v1/properties/sale/export?limit=201").status_code == 400
    assert client.get("/v1/properties/sale/export?page=0").status_code == 400
    assert client.get("/v1/properties/sale/export?bogus=1").status_code == 400
    r = client.get("/v1/properties/rent/export?limit=5")
    assert r.headers["vercel-cache-tag"] == "homz-api,properties:rent,export"


def test_freshness_reports_newest_scraped_at_per_segment(client, sample):
    body = client.get("/v1/freshness").json()
    assert body["success"]
    data = body["data"]
    assert set(data["properties"]) == {"sale", "rent", "commercial", "pg"} and set(data["projects"]) == {"residential", "commercial"}
    assert data["properties"]["sale"] and data["projects"]["residential"]  # ISO strings
    assert client.get("/v1/freshness?x=1").status_code == 400
