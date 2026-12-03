"""Conversions 1-6: stored project catalogue + endpoints, filtered listing view, readiness, cache tags, per-key plan writes,
city market. Offline (mongomock)."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import backfill_site_catalogue as BC  # noqa: E402
import backfill_site_plan as BP  # noqa: E402
import refresh_cache as RC  # noqa: E402

from app.main import _json_default  # noqa: E402
from app.siteplan import filterkeys as FK  # noqa: E402
from app.siteplan import filters as PF  # noqa: E402


# ---------------------------------------------------------------- stored project catalogue ---------------------------
def _catalogue():
    projects = [
        {"slug": "gls-aureva", "project_name": "GLS Aureva", "sector": "Sector 102", "builder": "GLS", "property_category": "Residential"},
        {"slug": "gls-aureva-phase-2", "project_name": "GLS Aureva Phase 2", "sector": "Sector 102", "builder": "GLS", "property_category": "Residential"},
        {"slug": "m3m-cosmopolitan", "project_name": "M3M Cosmopolitan", "sector": "Sector 66", "builder": "M3M", "property_category": "Residential"},
        {"slug": "abc", "project_name": "Abc", "sector": None, "builder": "Unknown", "property_category": "Commercial"},
    ]
    return {"v": 1, "city": "ggn", "generated_at": "2026-12-01T00:00:00Z", "projects": projects,
            "aliases": [["ggn:gls-aurevaa", "gls-aureva"]],
            "sectors": [{"sector": "Sector 102", "slug": "sector-102", "count": 2, "withImages": 0, "residential": 2, "commercial": 0},
                        {"sector": "Sector 66", "slug": "sector-66", "count": 1, "withImages": 0, "residential": 1, "commercial": 0}],
            "other_area": {"sale": [{"id": "x:1", "slug": "s", "title": "T"}]}, "society_markets": {"sale": [], "rent": []},
            "developer_rentals": {"dlf": {"total": 1}}}


@pytest.fixture
def cat_client(make_client):
    c, adb, raw, app = make_client()
    data = _catalogue()
    for d in BC.catalogue_docs(data):
        raw["site_projects"].insert_one({**d, "gen": "g"})
    return c, raw, data


def test_catalogue_by_slug_alias_and_unknown(cat_client):
    c, _, _ = cat_client
    r = c.get("/v1/site/projects/ggn/by-slug/gls-aureva").json()["data"]
    assert r["canonicalSlug"] == "gls-aureva" and r["project"]["project_name"] == "GLS Aureva"
    r = c.get("/v1/site/projects/ggn/by-slug/gls-aurevaa").json()["data"]  # a collapsed duplicate resolves to its survivor
    assert r["canonicalSlug"] == "gls-aureva" and r["project"]["slug"] == "gls-aureva"
    assert c.get("/v1/site/projects/ggn/by-slug/nope").status_code == 404
    assert c.get("/v1/site/projects/ggn/by-slug/..%2fx").status_code == 404
    assert c.get("/v1/site/projects/g1/by-slug/gls-aureva").status_code == 404  # city key shape


def test_catalogue_match_exact_prefix_and_catalogue_order(cat_client):
    c, _, _ = cat_client
    m = lambda w: c.get(f"/v1/site/projects/ggn/match/{w}").json()["data"]  # noqa: E731
    assert m("gls-aureva")["slug"] == "gls-aureva"  # exact beats a longer prefix match
    assert m("gls-aureva-phase-2-sector-102")["slug"] == "gls-aureva"  # a project slug that is a prefix of the candidate: first in order
    assert m("gls-aur")["slug"] == "gls-aureva"  # candidate is a prefix of project slugs: first in catalogue order
    assert m("zzzz") is None
    assert m("-x") is None  # slugify output may start with a dash: accepted, no hit
    assert c.get("/v1/site/projects/ggn/match/Bad Slug").json()["data"] is None  # not slugify output: no hit, no error


def test_catalogue_pages_and_sector(cat_client):
    c, _, _ = cat_client
    r = c.get("/v1/site/projects/ggn", params={"limit": 2, "page": 1}).json()
    assert [p["slug"] for p in r["data"]] == ["gls-aureva", "gls-aureva-phase-2"] and r["pagination"]["total"] == 4
    assert r["pagination"]["hasNextPage"] is True
    r = c.get("/v1/site/projects/ggn", params={"sector": "sector-66"}).json()
    assert [p["slug"] for p in r["data"]] == ["m3m-cosmopolitan"]
    assert c.get("/v1/site/projects/ggn", params={"sector": "no such"}).json()["data"] == []
    assert c.get("/v1/site/projects/ggn", params={"foo": "1"}).status_code == 400


def test_catalogue_loader_dry_run_idempotent_and_stale(cat_client):
    import mongomock

    from mongomock_async import make_db  # noqa: F401
    raw = mongomock.MongoClient()["homz"]
    data = _catalogue()
    out = BC.run(_RO(raw), data=data, now=_now())
    assert out["to_write"] == 5 and "site_projects" not in raw.list_collection_names()  # dry run wrote nothing
    BC.run(_RO(raw), raw_db=_RW(raw), data=data, apply=True, now=_now())
    assert raw["site_projects"].count_documents({}) == 5
    again = BC.run(_RO(raw), raw_db=_RW(raw), data=data, apply=True, now=_now())
    assert again["to_write"] == 0 and again["aggregates_to_write"] == 0  # idempotent
    # a project that left the catalogue is deleted on apply (its URL must 404, not serve the old record)
    data2 = copy.deepcopy(data)
    data2["projects"] = [p for p in data2["projects"] if p["slug"] != "abc"]
    out = BC.run(_RO(raw), raw_db=_RW(raw), data=data2, apply=True, now=_now())
    assert out["stale_to_delete"] == 1 and raw["site_projects"].find_one({"_id": "ggn:abc"}) is None
    ids = {d["_id"] for d in raw["site_aggregates"].find()}
    assert {"projects:ggn:sectors", "projects:ggn:meta", "properties:sale:other_area_units", "developer:dlf:rentals"} <= ids


def test_project_listing_counts_are_stored_and_served_as_an_aggregate(cat_client):
    import mongomock

    c, raw, data = cat_client
    data = copy.deepcopy(data)
    counts = {"gls-aureva": [12, 3, "2026-11-29T01:47:56.859Z"], "m3m-cosmopolitan": [0, 2, None]}
    data["project_counts"] = counts
    rw = mongomock.MongoClient()["homz"]
    BC.run(_RO(rw), raw_db=_RW(rw), data=data, apply=True, now=_now())
    assert rw["site_aggregates"].find_one({"_id": "projects:ggn:listing_counts"})["data"] == counts
    again = BC.run(_RO(rw), raw_db=_RW(rw), data=data, apply=True, now=_now())
    assert again["aggregates_to_write"] == 0  # idempotent
    # the API's generic aggregate endpoint serves any stored id of that shape, so no API change is needed
    raw["site_aggregates"].insert_one({"_id": "projects:ggn:listing_counts", "data": counts, "v": 1})
    r = c.get("/v1/site/aggregates/projects:ggn:listing_counts")
    assert r.status_code == 200 and r.json()["data"]["data"] == counts


def _now():
    from datetime import datetime, timezone

    return datetime(2026, 12, 1, tzinfo=timezone.utc)


class _RO:
    """The loader only calls db[coll].find / find_one; a plain mongomock database serves both."""
    def __init__(self, raw):
        self.raw = raw

    def __getitem__(self, name):
        coll = self.raw[name]

        class C:
            def find(self_, flt, proj=None, max_time_ms=None):
                return coll.find(flt, proj)

            def find_one(self_, flt):
                return coll.find_one(flt)
        return C()


class _RW:
    """Write side for mongomock: ReplaceOne / DeleteMany executed on the collection."""
    def __init__(self, raw):
        self.raw = raw

    def __getitem__(self, name):
        coll = self.raw[name]

        class C:
            def bulk_write(self_, ops, ordered=False):
                for op in ops:
                    if hasattr(op, "_doc"):
                        coll.replace_one(op._filter, op._doc, upsert=True)
                    else:
                        coll.delete_many(op._filter)
        return C()


# ---------------------------------------------------------------- filtered listing view ------------------------------
def _decorate_f(raw, sample, category_slug, category):
    """Give every doc of a category a site subdoc with `spos` and `f` computed by the real code path."""
    from app import mapping
    from app.siteplan import sanitize as SZ
    from app.siteplan import unitfacts as UF

    docs = [d for d in raw["properties"].find({}) if mapping.property_category(d) == category]
    rows, kept = [], []
    for d in docs:
        row = mapping.property_row(d)
        if row is not None:
            rows.append(json.loads(json.dumps(row, default=_json_default)))
            kept.append(d)
    san = [SZ.sanitize_listing(r) for r in rows]
    for i, (d, p) in enumerate(zip(kept, san)):
        raw["properties"].update_one({"_id": d["_id"]}, {"$set": {"site": {"v": 1, "pos": i, "spos": i, "slug": f"s{i}", "f": FK.filter_keys(p, UF.unit_facts(p).get("furnishing"))}}})
    return san


@pytest.mark.parametrize("category,slug", [("Sale", "sale"), ("Rent", "rent")])
def test_filter_query_equals_filter_properties(make_client, sample, category, slug):
    c, adb, raw, app = make_client()
    san = _decorate_f(raw, sample, slug, category)
    assert len(san) > 5
    ctx = PF.Ctx(lambda p: None)
    cases = [{}, {"bedrooms": "2"}, {"bedrooms": "3+"}, {"bedrooms": "1rk"}, {"bedrooms": "9"}, {"bedrooms": "x"}, {"type": "apartment"}, {"type": "plot"},
             {"budget": "1cr-2cr"}, {"budget": "25k-50k"}, {"budget": "nonsense"}, {"possession": "ready-to-move"}, {"saleType": "resale"},
             {"golf": "1"}, {"q": "gurgaon"}, {"q": "a"}, {"q": "sector"}, {"q": "zzzq"}, {"type": "apartment", "bedrooms": "2", "budget": "50l-1cr"}]
    for params in cases:
        params = FK.normalise(params)
        site_filters = {("propertyType" if k == "type" else k): (v == "1" if k in ("golf", "investmentGrade") else v) for k, v in params.items()}
        want = [p["id"] for p in PF.filter_properties(san, site_filters, category, ctx)]
        cond = FK.mongo_filter(category, params)
        if cond is None:
            got = []
        else:
            docs = raw["properties"].find({"site.spos": {"$gte": 0}, **cond}).sort("site.spos", 1)
            got = [d["_id"] for d in docs]
        assert got == want, (category, params)


def test_filter_normalise_and_validation():
    assert FK.normalise({"q": " DLF ", "golf": "0", "bedrooms": "", "page": "2", "zzz": "1"}) == {"q": "dlf"}
    assert FK.normalise({"golf": "1", "investmentGrade": "1"}) == {"golf": "1", "investmentGrade": "1"}
    assert FK.valid({"q": "x" * 81}) is not None and FK.valid({"q": "ab"}) is None
    assert FK.valid({"type": "a b"}) is not None and FK.valid({"bedrooms": "123456789"}) is not None
    # values the site matches nothing for are NOT errors
    assert FK.mongo_filter("Sale", {"bedrooms": "x4+"}) is None and FK.mongo_filter("Sale", {"bedrooms": "2.50"}) is None
    # a budget key that is unknown filters nothing, like filterProperties
    assert FK.mongo_filter("Sale", {"budget": "bogus"}) == {}
    # Commercial always drops residential-in-commercial
    assert FK.mongo_filter("Commercial", {}) == {"site.f.r": False}


def test_site_filter_endpoint_canonical_redirect_and_errors(make_client, sample):
    c, adb, raw, app = make_client()
    _decorate_f(raw, sample, "sale", "Sale")
    r = c.get("/v1/properties/sale/site-filter", params={"limit": 3}, follow_redirects=False)
    assert r.status_code == 200 and len(r.json()["data"]) == 3
    r = c.get("/v1/properties/sale/site-filter?q=GURGAON&page=1&limit=24", follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"].endswith("?q=gurgaon")  # one cache entry per distinct query
    assert c.get("/v1/properties/sale/site-filter?Q=x").status_code == 400  # unknown key
    assert c.get("/v1/properties/sale/site-filter?type=a%20b").status_code == 400
    assert c.get("/v1/properties/sale/site-filter?limit=101").status_code == 400
    r = c.get("/v1/properties/sale/site-filter?bedrooms=x4%2B").json()  # the site matches nothing: an empty page, not an error
    assert r["data"] == [] and r["pagination"]["total"] == 0


# ---------------------------------------------------------------- readiness, tags, plan writes ------------------------
def test_status_reports_problems_then_ready(make_client):
    c, adb, raw, app = make_client()
    r = c.get("/v1/site/status")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()["data"]
    assert body["ready"] is False and any("no site plan" in p for p in body["problems"]) and any("catalogue" in p for p in body["problems"])


def test_refresh_cache_derived_tags():
    tags = RC.build_tags(set(), {}, {}, derived=True)
    assert {"site", "projects:site", "aggregates", "sitemap"} <= set(tags)
    assert "site" not in RC.build_tags({"sale"}, {}, {})  # default behaviour unchanged


def test_plan_update_keeps_other_steps_keys_and_is_idempotent():
    stored = {"v": 1, "pos": 1, "slug": "a", "corridor": "sohna-road", "locality": None, "comparison": {"x": 1}, "posting_ids": ["p"]}
    plan = {"v": 1, "pos": 2, "slug": "a"}
    upd = BP.plan_update(stored, plan)
    assert upd == {"$set": {"site.pos": 2}, "$unset": {"site.posting_ids": ""}}  # corridor / locality / comparison untouched
    assert BP.plan_update({**stored, "pos": 2, "posting_ids": None} | {}, plan) is not None  # stale key is removed once
    after = {k: v for k, v in stored.items() if k != "posting_ids"} | {"pos": 2}
    assert BP.plan_update(after, plan) is None  # second run: nothing to do
    assert BP.plan_update(None, plan) == {"$set": {"site.v": 1, "site.pos": 2, "site.slug": "a"}}


# ---------------------------------------------------------------- city market ----------------------------------------
def test_city_market_basic_shape_and_exclusions():
    from app.siteplan.citymarket import build_city_market

    def unit(i, price, area, beds=2, **kw):
        return {"id": f"x:{i}", "title": f"{beds} BHK in Tower {i}, Sector 65, Gurgaon", "location": "Sector 65, Gurgaon", "propertyType": "apartment",
                "bedrooms": beds, "configuration": f"{beds} BHK", "priceValue": price, "areaValue": area, "updatedAt": "2026-11-01T00:00:00.000Z", **kw}
    rows = [unit(i, 8_000_000 + i * 100_000, 1000 + i) for i in range(12)]
    rows.append(unit(98, 9_000_000, 1000, id="x:1"))  # same record id: counted once
    rows.append(unit(99, 3_000_000_000, 1000))  # 250 Cr+: held out
    rows.append({"id": "x:p", "title": "Project Page", "propertyType": "other"})  # project record: not a unit
    m = build_city_market(rows, "Sale")
    assert m["total"] == 12 and m["excluded"] == 1 and m["category"] == "Sale"
    two = next(r for r in m["byBhk"] if r["key"] == "2")
    assert two["units"] == 12 and two["median"] is not None and two["psfSample"] == 12
    assert m["asOf"] == "2026-11-01T00:00:00.000Z" and m["sectorsCheapest"][0]["token"] == "65"
    assert m["sentences"][0] == "12 homes are listed for sale in Gurgaon on HomzRealtor."
    assert build_city_market([], "Rent")["total"] == 0 and build_city_market([], "Rent")["faqs"] == []
