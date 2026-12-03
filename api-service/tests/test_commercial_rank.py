"""Commercial order: the site's sortCompleteFirst (2026-11-29) sits between the RERA sort and the demotion."""
from datetime import datetime, timezone

from app import rank as R
from app.siteplan.build import build_site_plan

IMG = "https://img.squareyards.com/a/b/real-photo.jpg"
NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)


def row(i, *, complete=True, rera=False, photo=True, mb=False, reclassified=None):
    r = {"id": f"{'magicbricks' if mb else 'squareyards'}:{i}", "title": f"Shop {i}", "location": "Sector 1, Gurgaon",
         "images": [IMG] if photo else [], "reraId": "RERA-1" if rera else "", "listingType": "commercial", "isCommercial": True}
    if complete:
        r.update(priceValue=1_000_000.0, areaValue=500.0)
    if reclassified:
        r["reclassified"] = reclassified
    return r


def test_complete_listing_rule():
    assert R.is_complete_listing(row(1))
    assert R.is_complete_listing({"rentMonthly": 50000, "areaValue": 300})
    assert not R.is_complete_listing(row(1, complete=False))
    assert not R.is_complete_listing({"priceValue": 100, "areaValue": 0})
    assert not R.is_complete_listing(row(1, reclassified="residential-in-commercial"))
    assert not R.is_complete_listing({"priceValue": True, "areaValue": 5})
    from decimal import Decimal

    assert R.is_complete_listing({"priceValue": Decimal("20000015.0"), "areaValue": 474.0})  # Mongo Decimal128 prices
    assert not R.is_complete_listing({"priceValue": Decimal("0"), "areaValue": 474.0})


def test_commercial_groups_follow_tier_then_incomplete_then_no_rera():
    order = [
        row(1, rera=True), row(2), row(3, complete=False, rera=True), row(4, complete=False),
        row(5, mb=True, rera=True), row(6, mb=True), row(7, mb=True, complete=False, rera=True), row(8, mb=True, complete=False),
        row(9, photo=False, rera=True), row(10, photo=False), row(11, photo=False, complete=False, rera=True), row(12, photo=False, complete=False),
    ]
    assert [R.commercial_group_index(r) for r in order] == list(range(12))
    ranks = [R.rank_for_listing_row(r, None, i, True) for i, r in enumerate(order)]
    assert ranks == sorted(ranks, reverse=True) and len(set(ranks)) == 12


def test_sale_and_rent_keep_six_groups():
    r = row(1, complete=False)
    assert R.rank_for_listing_row(r, None, 5) == R.rank_for_listing_row(row(2), None, 5)  # completeness is ignored


def test_site_plan_spos_matches_the_sites_sort_for_commercial_only():
    rows = [row(1, complete=False, rera=True), row(2), row(3, complete=False), row(4, rera=True)]
    spos = lambda cat: {i: v["spos"] for i, v in ((r["id"], build_site_plan(rows, cat, NOW)[r["id"]]) for r in rows)}
    com = spos("Commercial")
    assert [i for i, _ in sorted(com.items(), key=lambda kv: kv[1])] == ["squareyards:4", "squareyards:2", "squareyards:1", "squareyards:3"]
    sale = spos("Sale")
    assert [i for i, _ in sorted(sale.items(), key=lambda kv: kv[1])] == ["squareyards:1", "squareyards:4", "squareyards:2", "squareyards:3"]
