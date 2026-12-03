"""The site-plan lookup endpoints, over mongomock with hand-written `site` subdocuments."""

from __future__ import annotations

import pytest


def _decorate(raw, n_sale=6):
    """Give the first sale docs a `site` subdoc: two share a slug (the first in `pos` must win)."""
    docs = list(raw["properties"].find({"listing_type": "sale"}).sort("_id", 1))[:n_sale]
    for i, d in enumerate(docs):
        site = {
            "v": 1, "hidden": False, "pos": i, "spos": n_sale - 1 - i,
            "slug": "dup-slug" if i in (1, 3) else f"slug-{i}", "tail": f"tail{i % 2}abc",
            "sector": "65" if i < 4 else "66", "society": "soc a" if i < 3 else "soc b",
            "society_slug": "soc-a" if i < 3 else "soc-b",
            "indexable": i % 2 == 0, "reasons": [], "canonical_slug": None, "project_record": False,
            "in_sitemap": i < 3,
        }
        raw["properties"].update_one({"_id": d["_id"]}, {"$set": {"site": site}})
    return [d["_id"] for d in docs]


@pytest.fixture
def api(make_client):
    c, adb, raw, app = make_client()
    ids = _decorate(raw)
    raw["site_aggregates"].insert_one({"_id": "properties:sale:meta", "total": 6})
    return c, ids


def test_by_slug_returns_first_in_segment_order(api):
    c, ids = api
    r = c.get("/v1/properties/sale/by-slug/dup-slug")
    assert r.status_code == 200
    body = r.json()["data"]
    assert body["row"]["id"] == ids[1] and body["site"]["pos"] == 1


def test_by_slug_unknown_and_malformed_are_404(api):
    c, _ = api
    assert c.get("/v1/properties/sale/by-slug/nope").status_code == 404
    assert c.get("/v1/properties/sale/by-slug/..%2f..").status_code == 404
    assert c.get("/v1/properties/rent/by-slug/slug-0").status_code == 404  # other category


def test_by_ids_in_segment_order_and_limits(api):
    c, ids = api
    r = c.get("/v1/properties/sale/by-ids", params={"ids": f"{ids[3]},{ids[0]},missing"})
    assert [e["row"]["id"] for e in r.json()["data"]] == [ids[0], ids[3]]
    assert c.get("/v1/properties/sale/by-ids", params={"ids": ",".join(["a"] * 31)}).status_code == 400


def test_by_tail(api):
    c, ids = api
    data = c.get("/v1/properties/sale/by-tail/tail0abc").json()["data"]
    assert [d["id"] for d in data] == [ids[0], ids[2], ids[4]]
    assert c.get("/v1/properties/sale/by-tail/x").json()["data"] == []


def test_site_page_is_a_range_on_spos(api):
    c, ids = api
    r = c.get("/v1/properties/sale/site-page", params={"page": 1, "limit": 2}).json()
    assert [e["row"]["id"] for e in r["data"]] == [ids[5], ids[4]]  # spos 0 and 1
    assert r["pagination"]["total"] == 6 and r["data"][0]["site"]["spos"] == 0
    assert set(r["data"][0]["site"]) <= {"slug", "canonical_slug", "project_record", "indexable", "reasons", "pos", "spos"}
    assert c.get("/v1/properties/sale/site-page", params={"limit": 101}).status_code == 400


def test_slice_by_sector_and_society(api):
    c, ids = api
    r = c.get("/v1/properties/sale/slice", params={"sector": "66"}).json()
    assert [e["row"]["id"] for e in r["data"]] == [ids[4], ids[5]] and r["pagination"]["total"] == 2
    r = c.get("/v1/properties/sale/slice", params={"society": "soc a", "order": "spos"}).json()
    assert [e["row"]["id"] for e in r["data"]] == [ids[2], ids[1], ids[0]]
    assert c.get("/v1/properties/sale/slice").status_code == 400


def test_sitemap_units_and_aggregate(api):
    c, ids = api
    r = c.get("/v1/sitemap/sale/units").json()
    assert [i["slug"] for i in r["data"]] == ["slug-0", "dup-slug", "slug-2"] and r["pagination"]["total"] == 3
    assert c.get("/v1/site/aggregates/properties:sale:meta").json()["data"] == {"total": 6}
    assert c.get("/v1/site/aggregates/missing").status_code == 404


def test_cors_flag(make_client):
    from dataclasses import replace  # noqa: F401

    c, *_ = make_client(cors_origins=("https://www.homzrealtor.com",))
    r = c.get("/v1/health", headers={"Origin": "https://www.homzrealtor.com"})
    assert r.headers.get("access-control-allow-origin") == "https://www.homzrealtor.com"
    r = c.get("/v1/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers
    c2, *_ = make_client()
    assert "access-control-allow-origin" not in c2.get("/v1/health", headers={"Origin": "https://www.homzrealtor.com"}).headers


def test_slice_by_society_slug(api):
    c, ids = api
    r = c.get("/v1/properties/sale/slice", params={"society_slug": "soc-b", "order": "spos"}).json()
    assert [e["row"]["id"] for e in r["data"]] == [ids[5], ids[4], ids[3]]


def test_listing_slug_may_start_with_a_hyphen_but_not_be_only_punctuation():
    from app.sitecatalog import LISTING_SLUG_RE

    assert LISTING_SLUG_RE.match("-10-bhk-villa-200-sq-yrd-for-rent-in-saraswati-kunj-gurgaon-37313735")
    assert LISTING_SLUG_RE.match("2-bhk-flat-37313735")
    for bad in ("", "-", "--", "..", "a/b", "a b", "x" * 241):
        assert not LISTING_SLUG_RE.match(bad), bad
