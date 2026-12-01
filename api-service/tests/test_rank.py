import feedfixtures as FX
from app import rank as R


def site_order(rows):
    """sortDemotedLast(sortByReraFirst(sortByImageFirst(list))) as stable Python sorts."""
    a = sorted(rows, key=lambda r: not R.has_valid_image(r["images"]))
    b = sorted(a, key=lambda r: not R.has_rera(r))
    tiers = [[], [], []]
    for r in b:
        tiers[R.demotion_tier(r)].append(r)
    return tiers[0] + tiers[1] + tiers[2]


def test_rank_groups_match_site_order(sample):
    rows = sample["sale"] + sample["rent"] + sample["commercial"]
    expected = [R.site_order_key(r) for r in site_order(rows)]
    docs = [(FX.property_doc(r), r) for r in rows]
    by_rank = [r for d, r in sorted(docs, key=lambda t: (-t[0]["display_rank"], t[0]["_id"]))]
    assert [R.site_order_key(r) for r in by_rank] == expected


def test_rank_is_positive_integer_and_group_decodable(sample):
    for r in sample["sale"]:
        d = FX.property_doc(r)
        assert isinstance(d["display_rank"], int) and d["display_rank"] > 0
        assert R.group_of_rank(d["display_rank"]) == R.group_index(r)


def test_coming_soon_counts_as_no_photo():
    row = {"id": "squareyards:1", "reraId": "", "images": [f"https://x/y/{R.COMING_SOON_IMAGE_HASH}.webp"]}
    assert R.demotion_tier(row) == 2
    assert R.demotion_tier({**row, "images": ["https://x/real.webp"]}) == 0
    assert R.demotion_tier({"id": "magicbricks:1", "images": ["https://x/real.webp"]}) == 1
    assert R.demotion_tier({"id": "magicbricks:1", "images": ["https://x/assets/images/logo.png"]}) == 2


def test_snapshot_rows_rank_by_feed_position_and_precede_new_rows(sample):
    from datetime import datetime, timezone

    row = sample["sale"][0]
    t_old = datetime(2024, 1, 1, tzinfo=timezone.utc)
    t_new = datetime(2026, 11, 1, tzinfo=timezone.utc)
    snap_early = R.rank_for_listing_row(row, t_old, 0)
    snap_late = R.rank_for_listing_row(row, t_new, 24000)
    new_newer = R.rank_for_listing_row(row, t_new, None)
    new_older = R.rank_for_listing_row(row, t_old, None)
    no_date = R.rank_for_listing_row(row, None, None)
    # same group: earlier feed position first, every snapshotted row before every new row,
    # new rows newest first, undated last
    assert snap_early > snap_late > new_newer > new_older > no_date >= R.group_index(row) * 0 + (5 - R.group_index(row)) * R.GROUP_SPAN + 1
    for r in (snap_early, snap_late, new_newer, new_older, no_date):
        assert R.group_of_rank(r) == R.group_index(row)


def test_snapshot_never_crosses_group_boundary():
    assert R.tiebreak_snapshot(0) < R.GROUP_SPAN
    assert R.tiebreak_snapshot(10**12) >= R.SNAPSHOT_BASE
    assert R.tiebreak_new(__import__("datetime").datetime(2999, 1, 1)) < R.SNAPSHOT_BASE
