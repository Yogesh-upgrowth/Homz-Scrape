"""Aggregates port: edge cases on small fixtures (the exact gate over the real feed is
scripts/check_aggregate_parity.py) and the post-scrape script's dry-run / apply / idempotence."""

import copy
import sys
from datetime import datetime, timezone
from pathlib import Path

import mongomock
import pytest

import feedfixtures as FX
from app.readonly import ReadOnlyDatabase
from app.siteplan import aggregates as A
from app.siteplan import facets as F
from app.siteplan import filters as FL
from app.siteplan import comparison as C
from app.siteplan import hubcuts as HC
from app.siteplan import location as L

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backfill_site_aggregates as BSA  # noqa: E402


# ---- location (listingLocation.ts) ---------------------------------------------------------------

@pytest.mark.parametrize(
    "location,title,expected",
    [
        ("Sector 65, Golf Course Extension Road, Gurgaon", "", "65"),
        ("Sec-82A Gurgaon", "", "82a"),
        ("Sector 4, Sohna", "", None),  # another town's numbering
        ("Sector 48, Sohna Road", "", "48"),  # a Gurgaon corridor, not Sohna town
        ("Sector 120", "", None),  # above Gurgaon's numbering
        ("", "3 BHK in Sector 7 near Noida expressway link", None),  # other town named near the mention
        ("Gurgaon", "2 BHK, sector 56", "56"),  # falls through to the title
        ("Sector 5 B", "", "5b"),  # JS \s matches NBSP
        (None, None, None),
    ],
)
def test_sector_token(location, title, expected):
    assert L.listing_sector_token({"location": location, "title": title}) == expected


def test_sector_token_offsets_are_utf16_like_js():
    # 20 astral characters count as 40 UTF-16 units in JS: Noida at 41+ units away is outside the window.
    blob = "Sector 9 " + "\U0001F600" * 20 + " noida"
    assert L.listing_sector_token({"location": blob}) == "9"
    close = "Sector 9 " + "\U0001F600" * 10 + " noida"
    assert L.listing_sector_token({"location": close}) is None


def test_corridor_and_locality():
    assert L.listing_corridor_slug({"location": "Golf Course Ext Road"}) == "golf-course-extension-road"
    assert L.listing_corridor_slug({"title": "on Golf Course Road"}) == "golf-course-road"
    assert L.listing_corridor_slug({"location": "nowhere"}) is None
    assert L.listing_locality_slug({"title": "DLF City Phase-III flat"}) == "dlf-phase-3"
    assert L.listing_locality_slug({"location": "Sushant Lok Phase 2"}) == "sushant-lok-2"


# ---- filters / facets ----------------------------------------------------------------------------

def test_compute_facets_orders_by_count_then_first_seen():
    rows = [
        {"propertyType": "villa", "bedrooms": 4, "configuration": "4 BHK"},
        {"propertyType": "apartment", "bedrooms": 1, "configuration": "1 RK"},
        {"propertyType": "apartment", "bedrooms": 2},
        {"propertyType": "plot"},
        {"propertyType": "weird_type", "bedrooms": 0},
    ]
    f = FL.compute_facets(rows)
    assert [o["value"] for o in f["propertyTypes"]] == ["apartment", "villa", "plot", "weird_type"]
    assert f["propertyTypes"][3]["label"] == "weird_type"  # unknown type labels itself
    assert f["bedrooms"] == [1, 2, 4] and f["rk"] == [1]


def test_filter_bedrooms_budget_and_commercial():
    ctx = FL.Ctx(lambda p: None)
    rows = [{"bedrooms": 3, "priceValue": 9_999_999}, {"bedrooms": 5, "priceValue": 10_000_000}, {"bedrooms": 1, "configuration": "1 RK", "rentMonthly": 20000}]
    assert len(FL.filter_properties(rows, {"bedrooms": "4+"}, "Sale", ctx)) == 1
    assert len(FL.filter_properties(rows, {"bedrooms": "1rk"}, "Rent", ctx)) == 1
    assert len(FL.filter_properties(rows[:2], {"budget": "under-1cr"}, "Sale", ctx)) == 1  # upper bound exclusive
    assert len(FL.filter_properties(rows[2:], {"budget": "under-25k"}, "Rent", ctx)) == 1  # priceValue ?? rentMonthly
    comm = [{"reclassified": "residential-in-commercial"}, {}]
    assert len(FL.filter_properties(comm, {}, "Commercial", ctx)) == 1


def test_location_hub_resolution_is_canonical_only():
    assert F.resolve_location_hub("Sale", "sector-065") is None
    assert F.resolve_location_hub("Sale", "sector-65")["filters"] == {"sector": "65"}
    assert F.resolve_location_hub("Rent", "3-bhk-in-sector-82a")["filters"] == {"sector": "82a", "bedrooms": "3"}
    assert F.resolve_location_hub("Commercial", "3-bhk-in-sector-82a") is None
    assert F.resolve_location_hub("Pg", "dlf-phase-2") is None  # locality hubs: Sale and Rent only
    assert F.resolve_location_hub("Sale", "builder-floors-in-dlf-phase-2")["propertyType"] == "builder_floor"
    assert F.resolve_location_hub("Sale", "sohna-road")["location"] == {"kind": "corridor", "slug": "sohna-road"}


# ---- dates ---------------------------------------------------------------------------------------

def test_js_date_parsing_truncates_to_ms_and_applies_offset():
    assert A.iso_ms(A.parse_js_date_ms("2026-11-30T10:20:30.123987+05:30")) == "2026-11-30T04:50:30.123Z"
    assert A.iso_ms(A.parse_js_date_ms("2026-11-30T10:20:30Z")) == "2026-11-30T10:20:30.000Z"
    assert A.parse_js_date_ms("not a date") is None and A.parse_js_date_ms(None) is None
    assert A.max_date_iso(["2026-01-01T00:00:00Z", None, "2026-03-01T00:00:00Z", "x"]) == "2026-03-01T00:00:00.000Z"


# ---- build_aggregates on a synthetic segment -----------------------------------------------------

def _row(i, sector="65", beds=3, ptype="apartment", price=10_000_000 + 1, **kw):
    return {
        "id": f"magicbricks:{i:08x}", "title": f"{beds} BHK Flat in Sector {sector}", "location": f"Sector {sector}, Gurgaon",
        "propertyType": ptype, "bedrooms": beds, "priceValue": price, "areaValue": 1500, "size": "1500 sq ft",
        "listingType": "sale", "images": [], "updatedAt": f"2026-11-{(i % 28) + 1:02d}T00:00:00.000000+00:00", **kw,
    }


def _deps():
    return A.Deps(
        furnishing_of=lambda p: None, review_ok=lambda p: p.get("ok", True), slug_of=lambda p: p["id"],
        society_of=lambda p: None, floor_number_of=lambda p: None,
    )


def test_build_aggregates_gates_hubs_and_pages():
    rows = [_row(i) for i in range(9)] + [_row(100 + i, sector="66") for i in range(7)]
    rows.append({**_row(200), "id": "squareyards:10581254"})  # hidden id: not on pages, still in the sitemap rows
    plan = {r["id"]: {"canonicalSlug": None} for r in rows}
    out = A.build_aggregates(rows, plan, "Sale", _deps())
    assert out["meta"]["total"] == 16  # hidden dropped
    assert out["sector_counts"] == {"65": 9, "66": 7}
    slugs = [h["slug"] for h in out["location_hubs"]]
    assert slugs == ["sector-65"]  # 66 has 7 < MIN_HUB_LISTINGS
    sm = out["sitemap"]
    names = [f["slug"] for f in sm["facets"]]
    assert "3-bhk" in names and "sector-65" in names and "3-bhk-in-sector-65" in names
    assert "sector-66" not in names  # reviewable subset: 7 < 8
    assert sm["reviewable"] == 17  # the sitemap's rows keep the hidden id


def test_sitemap_counts_units_once_and_caps_pages():
    rows = [_row(i, price=10_000_000 + i) for i in range(60)]
    # the second half are duplicate postings: their canonical slug is the first half's slug
    plan = {r["id"]: {"canonicalSlug": rows[i - 30]["id"] if i >= 30 else None} for i, r in enumerate(rows)}
    out = A.build_aggregates(rows, plan, "Sale", _deps())
    three = next(f for f in out["sitemap"]["facets"] if f["slug"] == "3-bhk")
    assert three["pages"] == 2  # 30 units / 24 per page = 2 pages
    rows = [_row(i, price=10_000_000 + i) for i in range(200)]
    plan = {r["id"]: {"canonicalSlug": None} for r in rows}
    three = next(f for f in A.build_aggregates(rows, plan, "Sale", _deps())["sitemap"]["facets"] if f["slug"] == "3-bhk")
    assert three["pages"] == F.SITEMAP_MAX_PAGE  # capped


def test_unreviewable_rows_stay_out_of_hub_gates_but_in_page_counts():
    rows = [_row(i, ok=(i >= 5)) for i in range(9)]  # 4 reviewable of 9
    plan = {r["id"]: {"canonicalSlug": None} for r in rows}
    out = A.build_aggregates(rows, plan, "Sale", _deps())
    assert [h["slug"] for h in out["location_hubs"]] == ["sector-65"]  # page-side hubs count all 9
    assert out["sitemap"]["hubs"]["location"] == []  # sitemap hubs count the 4 reviewable


def test_commercial_and_pg_have_no_hubs_or_facets():
    rows = [_row(i) for i in range(10)]
    plan = {}
    for cat in ("Commercial", "Pg"):
        out = A.build_aggregates(rows, plan, cat, _deps())
        assert out["sitemap"]["facets"] == [] and out["location_hubs"] == [] and out["city_cuts"] is None


# ---- hub cuts ---------------------------------------------------------------------------------------

def test_confirmed_sqft_requires_sqft_only_text():
    assert HC.confirmed_sqft({"areaValue": 1200, "size": "1200 sq.ft"}) == 1200
    assert HC.confirmed_sqft({"areaValue": 1200, "size": "1200 sqft sqyd sqm acre"}) is None
    assert HC.confirmed_sqft({"areaValue": 1200, "size": "200 sq yd"}) is None
    assert HC.confirmed_sqft({"areaValue": 0, "size": "1200 sqft"}) is None


def test_js_round_is_half_up_not_bankers():
    assert HC.js_round(2.5) == 3 and HC.js_round(0.5) == 1 and HC.median([1, 2]) == 2 and HC.median([2, 3]) == 3


def test_city_cuts_dedupes_units_and_needs_eight():
    rows = [_row(i, beds=2, price=10_000_000 + i * 100_000, areaValue=1000 + i) for i in range(8)]
    rows += [dict(rows[0], id="other:dup")]  # same unit again: counted once
    cuts = HC.city_cuts(rows, "Sale", lambda p: None, lambda p: None)
    assert cuts["bhk:2"]["cityCount"] == 8
    assert cuts["bhk:3"] is None and cuts["type:builder_floor"] is None
    cuts7 = HC.city_cuts(rows[:7], "Sale", lambda p: None, lambda p: None)
    assert cuts7["bhk:2"] is None


# ---- the script ------------------------------------------------------------------------------------

class _NoMaxTime:
    def __init__(self, coll):
        self._c, self.name = coll, coll.name

    def find(self, *a, **kw):
        kw.pop("max_time_ms", None)
        return self._c.find(*a, **kw)

    def find_one(self, *a, **kw):
        return self._c.find_one(*a, **kw)


class _Shim:
    def __init__(self, coll):
        self._c = coll

    def bulk_write(self, ops, ordered=False):
        for op in ops:
            if any(k.startswith("$") for k in op._doc):
                self._c.update_one(op._filter, op._doc)
            else:
                self._c.replace_one(op._filter, op._doc, upsert=True)


class _DB:
    def __init__(self, raw, wrap):
        self.raw, self.wrap = raw, wrap

    def __getitem__(self, n):
        return self.wrap(self.raw[n])


def test_script_is_dry_by_default_idempotent_and_writes_only_site_aggregates(sample):
    raw = mongomock.MongoClient()["homz"]
    docs = [FX.property_doc(r) for r in sample["sale"][:60] + sample["rent"][:40]]
    raw["properties"].insert_many(copy.deepcopy(docs))
    ro = ReadOnlyDatabase(_DB(raw, _NoMaxTime))
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)

    dry = BSA.run(ro, now=now)
    assert dry["sale"]["rows"] > 0 and dry["sale"]["to_write"] == dry["sale"]["docs"] == 10
    assert "site_aggregates" not in raw.list_collection_names()  # nothing written

    BSA.run(ro, raw_db=_DB(raw, _Shim), apply=True, now=now)
    ids = {d["_id"] for d in raw["site_aggregates"].find()}
    assert "properties:sale:facets" in ids and "properties:rent:sitemap" in ids and "properties:sale:city_cuts" in ids
    again = BSA.run(ro, raw_db=_DB(raw, _Shim), apply=True, now=now)
    assert all(s["to_write"] == 0 for s in again.values())
    assert raw["properties"].count_documents({}) == len(docs)  # properties untouched
    assert set(raw.list_collection_names()) == {"properties", "site_aggregates"}


def test_script_apply_refused_without_env_gate():
    import os
    import subprocess

    env = {k: v for k, v in os.environ.items() if k != "HOMZ_ALLOW_WRITES"}
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "backfill_site_aggregates.py"), "--apply", "--uri", "mongodb://127.0.0.1:1/x"], capture_output=True, text=True, env=env)
    assert r.returncode == 2 and "HOMZ_ALLOW_WRITES=1" in r.stderr


# ---- unit comparison (unitComparison.ts) -----------------------------------------------------------

def test_js_number_formatting():
    assert C.js_to_fixed(1.125, 2) == "1.13"  # JS toFixed: tie goes up (Python's '%.2f' gives 1.12)
    assert C.js_to_fixed(0.005, 2) == "0.01" and C.js_to_fixed(2.5, 0) == "3"
    assert C.format_inr(11_250_000) == "₹1.13 Cr"
    assert C.format_inr(2_500_000) == "₹25 Lakh" and C.format_inr(2_550_000) == "₹25.50 Lakh"
    assert C.format_inr(99_999.5) == "₹1,00,000"  # under 1 lakh: exact rupees, halfExpand
    assert C.format_inr_exact(12345678) == "₹1,23,45,678" and C.format_inr_exact(0) == "₹0"
    assert C.format_inr_exact(None) is None
    assert C.to_locale_en_in(1234567.5) == "12,34,568"


def test_ordinal_matches_js_array_quirks():
    # JS: suffix[(v-20)%10] || suffix[v] || suffix[0]; negative indexes are undefined, not wrapped
    assert [C.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 101, 111)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "101st", "111th"]


def test_bhk_key_and_words():
    assert C.bhk_key_of({"bedrooms": 2.5}) == "3"  # Math.round, half up
    assert C.bhk_key_of({"bedrooms": 9}) == "6"
    assert C.bhk_key_of({"configuration": "3 BHK"}) == "3" and C.bhk_key_of({"title": "Studio flat"}) == "studio"
    assert C.bhk_key_of({}) == "other"
    assert C.bhk_words("3") == "three-bedroom" and C.bhk_words("6") == "6+ BHK" and C.bhk_numeric("6") == "6+ BHK"


def test_comparison_society_rank_and_yield():
    def u(i, price, side_rent=False, area=1000):
        return {"id": "m:%d" % i, "propertyType": "apartment", "bedrooms": 2, "areaValue": area,
                "priceValue": None if side_rent else price, "rentMonthly": price if side_rent else None}

    facts = lambda p: {"floor": None, "facing": None, "furnishing": None}  # noqa: E731
    cmp = C.Comparer(facts, lambda f: "")
    mk = lambda lst: C.Rows(lst, facts, lambda f: "")  # noqa: E731
    sale = [u(i, 9_000_000 + i * 500_000, area=1000 + i) for i in range(5)]
    rent = [u(100 + i, 30_000 + i * 1000, True, area=1000 + i) for i in range(4)]
    out = cmp.build(sale[0], mk(sale), None, mk(rent), None, side="sale", society_name="Green Heights", sector_label=None, sector_price=None)
    assert out["comparisons"] == 3 and len(out["sentences"]) == len(out["facts"]) == 3
    assert out["sentences"][0].startswith("At ₹9,000 per sq ft this is the lowest of the 5 two-bedroom flats listed for sale in Green Heights")
    assert out["facts"][-1]["label"] == "Gross yield"
    # no BHK -> nothing is said
    assert cmp.build({"id": "x", "propertyType": "plot"}, None, None, None, None, side="sale", society_name="S", sector_label=None, sector_price=None)["comparisons"] == 0


def test_script_with_comparison_writes_only_on_docs_with_a_site_plan(sample):
    raw = mongomock.MongoClient()["homz"]
    docs = [FX.property_doc(r) for r in sample["sale"][:60] + sample["rent"][:60]]
    planned = {d["_id"] for d in docs[:30]}
    for d in docs:
        if d["_id"] in planned:
            d["site"] = {"pos": 1, "slug": "x"}
    raw["properties"].insert_many(copy.deepcopy(docs))
    ro = ReadOnlyDatabase(_DB(raw, _NoMaxTime))
    dry = BSA.run(ro, with_comparison=True, categories=("sale", "rent"))
    assert dry["sale"]["comparison"]["to_write"] > 0 and raw["properties"].count_documents({"site.comparison": {"$exists": True}}) == 0
    BSA.run(ro, raw_db=_DB(raw, _Shim), apply=True, with_comparison=True, categories=("sale", "rent"))
    with_cmp = {d["_id"] for d in raw["properties"].find({"site.comparison": {"$exists": True}})}
    assert with_cmp and with_cmp <= planned  # only docs that already had site.pos
    again = BSA.run(ro, raw_db=_DB(raw, _Shim), apply=True, with_comparison=True, categories=("sale", "rent"))
    assert again["sale"]["comparison"]["to_write"] == 0 and again["rent"]["comparison"]["to_write"] == 0
    assert all(d["site"]["slug"] == "x" for d in raw["properties"].find({"_id": {"$in": list(with_cmp)}}))  # other site fields kept


def test_script_with_location_sets_only_dotted_fields(sample):
    raw = mongomock.MongoClient()["homz"]
    docs = [FX.property_doc(r) for r in sample["sale"][:60]]
    for d in docs:
        d["site"] = {"pos": 1, "slug": "keep"}
    raw["properties"].insert_many(copy.deepcopy(docs))
    ro = ReadOnlyDatabase(_DB(raw, _NoMaxTime))
    BSA.run(ro, raw_db=_DB(raw, _Shim), apply=True, categories=("sale",), with_location=True)
    got = list(raw["properties"].find())
    assert all(d["site"]["slug"] == "keep" and d["site"]["pos"] == 1 for d in got)
    assert any(d["site"].get("corridor") or d["site"].get("locality") for d in got) or all("corridor" in d["site"] for d in got)
    again = BSA.run(ro, raw_db=_DB(raw, _Shim), apply=True, categories=("sale",), with_location=True)
    assert again["sale"]["location"]["to_write"] == 0
