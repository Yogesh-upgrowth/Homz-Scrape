"""app/siteplan: JS-semantics helpers, rule edge cases, and an offline golden comparison against the site's real TS.

tests/fixtures/siteplan_golden.json holds a feed subset plus what the site's own TypeScript computed for it
(scripts/make_siteplan_golden.py). The full-feed gate is scripts/check_plan_parity.py (needs node).
"""

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.siteplan import textutil as T
from app.siteplan.build import build_site_plan
from app.siteplan.plan import build_index_plan
from app.siteplan.sanitize import is_project_record, sanitize_listing
from app.siteplan.slug import extract_project_name, slug_for_property, slugify
from app.siteplan.unitfacts import area_sqft_from, deposit_from, facing_from, floor_from, floor_label

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "siteplan_golden.json").read_text(encoding="utf8"))
FIELDS = ["pos", "spos", "slug", "tail", "sector", "society", "society_slug", "indexable", "reasons", "canonical_slug", "posting_ids",
          "project_record", "price_ctx", "similar", "in_sitemap"]


def test_js_helpers():
    assert T.js_round(2.5) == 3 and T.js_round(-2.5) == -2 and T.js_round(0.49999999999999994) == 0
    assert T.js_str(5.0) == "5" and T.js_str(2.5) == "2.5" and T.js_str(1e21) == "1e+21"
    assert T.js_trim("﻿ a  ") == "a"
    assert T.js_parse_float("1.5abc") == 1.5 and T.js_parse_int("12ab") == 12
    assert T.parse_date_ms("2026-10-23") == 1792713600000
    assert T.parse_date_ms("2026-10-23T10:00:00Z") == 1792713600000 + 36_000_000
    assert T.parse_date_ms("2026-02-30") is None and T.parse_date_ms("not a date") is None
    assert T.jsre(r"\s").search(" ") and not T.jsre(r"\d").search("٣")
    assert T.jsre(r"a$").search("a\n") is None  # JS `$` is end of string only
    assert T.text_key("  Emaar   Palm\tGardens ") == "emaar palm gardens" and T.text_key("  ") is None


def test_slug_and_project_name():
    assert slugify("  3 BHK Flat, Sector 65 (New)! ") == "3-bhk-flat-sector-65-new"
    assert slug_for_property({"title": "2 BHK in X", "id": "magicbricks:4d423835363835363135"}) == "2-bhk-in-x-35363135"
    assert slug_for_property({"id": "a:b:xyz"}) == "property-xyz"
    p = {"title": "3 BHK Apartment for Sale in Emaar Emerald Hills, Sector 65", "specifications": []}
    assert extract_project_name(p) == "Emaar Emerald Hills"
    assert extract_project_name({"title": "x in Sector 4", "specifications": [{"heading": " Project ", "value": "N/A"}]}) is None


def test_unit_facts_parsers():
    assert floor_from("2(Out of 4 Floors)", "apartment", True) == {"number": 2, "total": 4}
    assert floor_from("4(Out of 4 Floors)", "apartment", True) == {"number": 4, "total": None}
    assert floor_from("Ground(Out of 3 Floors)", "villa", False) == {"number": 0, "total": 3}
    assert floor_label({"number": 12, "total": 33}) == "12th of 33" and floor_label({"number": 22, "total": None}) == "22nd"
    assert area_sqft_from("1800 sqft sqft sqyrd") == 1800 and area_sqft_from("300 Sq.Yd. Sq.ft.") == 2700
    assert deposit_from("Two Month") == {"months": 2} and deposit_from("Zero Deposit") == {"months": 0}
    assert facing_from("North - East facing") == "North-East" and facing_from("sky") is None


def test_sanitize_rules():
    sco = {"id": "x:1", "title": "Shop cum office in Sector 5", "propertyType": "apartment"}
    assert sanitize_listing(sco)["propertyType"] == "retail_shop" and sanitize_listing(sco)["reclassified"]
    clean = {"id": "x:2", "title": "2 BHK flat", "propertyType": "apartment", "bedrooms": 2}
    assert sanitize_listing(clean) is clean
    comp = {"id": "x:3", "title": "t", "aboutProject": ["Nice flat. Square Yards legal team helps you. Good view."]}
    assert sanitize_listing(comp)["aboutProject"] == ["Nice flat. Good view."]
    wh = {"id": "x:4", "title": "3 BHK flat", "propertyType": "warehouse", "bedrooms": 3}
    s = sanitize_listing(wh)
    assert s["propertyType"] == "apartment" and s["reclassified"] == "residential-in-commercial"
    assert is_project_record({"title": "WorldMark"}) and not is_project_record({"bedrooms": 2})
    sohna = {"id": "x:5", "location": "Sector 4, Gurgaon", "title": "Sohna Sector 4 flat"}
    assert sanitize_listing(sohna)["location"] == "Sector 4, Sohna"
    phone = {"id": "x:6", "title": "t", "specifications": [{"heading": "Note", "value": "call 9876543210"}, {"heading": "Floor", "value": "2"}]}
    assert sanitize_listing(phone)["specifications"] == [{"heading": "Floor", "value": "2"}]


NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _row(i, price=1.0e7, **kw):
    base = {
        "id": f"magicbricks:{i:08x}", "title": f"3 BHK Apartment for Sale in Alpha Heights, Sector 65 {i}",
        "location": "Sector 65, Gurgaon", "propertyType": "apartment", "bedrooms": 3, "areaValue": 1700, "priceValue": price,
        "images": [f"https://x.public.blob.vercel-storage.com/{i}.jpg"], "lastSeenAt": "2026-11-30",
        "specifications": [{"heading": "Floor", "value": "5(Out of 12 Floors)"}, {"heading": "Facing", "value": "East"}],
    }
    base.update(kw)
    return base


def _plan(rows, now=NOW):
    return build_index_plan([sanitize_listing(r) for r in rows], "Sale", int(now.timestamp() * 1000), now.year)


def test_duplicates_fold_to_one_representative():
    a, b = _row(1, 1.0e7), _row(2, 1.02e7, images=["https://x.public.blob.vercel-storage.com/1.jpg"])
    plan = _plan([a, b])
    reps = [i for i, d in plan.items() if d.get("postingIds")]
    dups = [i for i, d in plan.items() if d["reasons"] == ["duplicate"]]
    assert len(reps) == 1 and len(dups) == 1
    assert plan[dups[0]]["canonicalSlug"] == slug_for_property(a if reps[0] == a["id"] else b)
    assert set(plan[reps[0]]["postingIds"]) == {a["id"], b["id"]}


def test_far_prices_do_not_cluster_and_freshness_uses_source_run():
    plan = _plan([_row(1, 1.0e7), _row(2, 1.4e7)])
    assert all(not d.get("postingIds") and d["canonicalSlug"] is None for d in plan.values())
    old = _row(3, lastSeenAt="2026-09-01")
    newer = _row(4, lastSeenAt="2026-11-30")
    plan = _plan([old, newer] + [_row(10 + i) for i in range(30)])
    assert "stale" in plan[old["id"]]["reasons"] and "stale" not in plan[newer["id"]]["reasons"]
    expired = _plan([_row(1)], now=datetime(2027, 8, 1, tzinfo=timezone.utc))
    assert "stale" in expired[_row(1)["id"]]["reasons"]


def test_hidden_listing_is_dropped_for_pages_but_kept_for_the_sitemap():
    rows = [_row(1), {**_row(2), "id": "squareyards:10581254"}]
    out = build_site_plan(rows, "Sale", NOW)
    assert out["squareyards:10581254"]["hidden"] is True and "in_sitemap" in out["squareyards:10581254"]
    assert out[rows[0]["id"]]["pos"] == 0 and out[rows[0]["id"]]["spos"] == 0


@pytest.mark.parametrize("category", ["Sale", "Rent"])
@pytest.mark.parametrize("which", [0, 1])
def test_matches_the_real_typescript_on_the_golden_subset(category, which):
    seg = GOLDEN["segments"][category]
    now = datetime.fromisoformat(GOLDEN["nows"][which].replace("Z", "+00:00"))
    built = build_site_plan(copy.deepcopy(seg["rows"]), category, now)
    exp = seg["expected"][which]
    got = {k: v for k, v in built.items() if not v.get("hidden")}
    assert set(got) == set(exp["rows"])
    for rid, e in exp["rows"].items():
        for f in FIELDS:
            ev, gv = e.get(f), got[rid].get(f)
            assert ev == gv, (rid, f, ev, gv)
    for rid, h in exp["hidden"].items():
        assert built[rid]["hidden"] and built[rid]["in_sitemap"] == h["in_sitemap"] and built[rid]["slug"] == h["slug"]
    # the subset really exercises the rules
    reasons = {r for e in exp["rows"].values() for r in e["reasons"]}
    assert {"duplicate", "no-comparison", "facts"} <= reasons
    assert any(e.get("posting_ids") for e in exp["rows"].values()) and any(e["price_ctx"] for e in exp["rows"].values())
