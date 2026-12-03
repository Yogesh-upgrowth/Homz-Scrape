"""display_rank: one stored integer that reproduces the site's listing order.

The site (Homzrealtor lib/listings/segmentCache.ts) orders each segment with

    sortDemotedLast(sortByReraFirst(sortByImageFirst(data)))

All three are stable sorts, so the final order is the lexicographic order of

    (demotion tier, has-no-RERA, has-no-valid-image, original feed order)

where tier = 2 when there is no usable photo, 1 for a MagicBricks listing with a
photo, 0 otherwise. Inside tiers 0 and 1 every row has a photo, and in tier 2 none
does, so the image key is constant within a tier and the order reduces to
(tier, has-no-RERA, original order). That gives six groups.

    rank = group_score * 10**10 + tiebreak          (higher ranks first, so the
                                                     index is {display_rank: -1})
    group_score = 5 - (tier * 2 + (0 if RERA else 1))   -> 5 (best) .. 0

Tiebreak inside a group (owner decision, option (b), see DECISIONS_NEEDED #3):

  * Rows with a `feed_pos` SNAPSHOT (their index in the exporter's data/feed/<segment>.json,
    captured once at backfill time) rank by it, earlier position first. tiebreak =
    SNAPSHOT_BASE + (SNAPSHOT_SPAN - feed_pos), always >= SNAPSHOT_BASE. On cut-over the
    first pages are therefore row-for-row what the site renders from the feed today.
  * Rows WITHOUT a snapshot (added by the scraper after the backfill) come AFTER every
    snapshotted row of the same group, NEWEST first_seen_at first:
    tiebreak = min(first_seen epoch seconds, SNAPSHOT_BASE - 1). A missing date ranks last (1).
    Doc-local, so one document is ranked without renumbering its neighbours, and
    rank order = (group, snapshotted by feed position, then new rows newest first, then _id).

0 means "not served": unpublishable rows (feed `is_publishable` false) and
duplicates (canonical_id set). The API lists only `display_rank > 0`.

Projects keep their simpler rule (own-image projects first, then oldest first_seen_at): the
site has no single global project order to match.

The six-group structure and the snapshot ordering are verified row for row against the site's
real TypeScript sorts by scripts/check_rank_parity.py.
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from typing import Any, Mapping

GROUP_SPAN = 10**10

COMING_SOON_IMAGE_HASH = "3d29ea7b7e9fbe0da72051ceca0477f2f2fb6f8125aaa5408cce43eacdf7877d"

_IMG_RE = re.compile(r"\.(jpg|jpeg|png|webp)(\?|$)", re.I)
_CHROME_PATH_RE = re.compile(
    r"/assets/images/|/ui-assets/images/|/developerlogo/|/tn-projectflagship/|/connect/profilepic/", re.I
)
_COVER_BOOST = [
    re.compile(p, re.I)
    for p in (
        r"-tower-view",
        r"-apartment-exteriors",
        r"-villa-view",
        r"-commercial-exteriors",
        r"-project-large-image",
        r"-entrance-view",
        r"-clubhouse-external-image",
    )
]
_COVER_DEMOTE = re.compile(r"-location-image|-floor-plans?|-specification|-site-plan|-master-plan-image", re.I)


def _cover_rank(url: str) -> int:
    for i, pat in enumerate(_COVER_BOOST):
        if pat.search(url):
            return i
    return 100 if _COVER_DEMOTE.search(url) else 50


def valid_images(images: list[str] | None) -> list[str]:
    """Port of validImages() in lib/intelligence/view-model.ts."""
    cleaned = [u for u in (images or []) if isinstance(u, str) and _IMG_RE.search(u) and not _CHROME_PATH_RE.search(u)]
    ranked = sorted(enumerate(cleaned), key=lambda p: (_cover_rank(p[1]), p[0]))
    return [u for _, u in ranked][:10]


def has_valid_image(images: list[str] | None) -> bool:
    return any(COMING_SOON_IMAGE_HASH not in u for u in valid_images(images))


def has_rera(row: Mapping[str, Any]) -> bool:
    value = row.get("reraId")
    return bool(value and str(value).strip())


def listing_source(row: Mapping[str, Any]) -> str:
    return str(row.get("id") or "").split(":")[0].lower()


def demotion_tier(row: Mapping[str, Any]) -> int:
    if not has_valid_image(row.get("images")):
        return 2
    return 1 if listing_source(row) == "magicbricks" else 0


def group_index(row: Mapping[str, Any]) -> int:
    """0 = first group on the site ... 5 = last."""
    return demotion_tier(row) * 2 + (0 if has_rera(row) else 1)


def _positive(v: Any) -> bool:
    # prices come out of Mongo as Decimal (Decimal128), areas as float; JS `typeof` is only about numbers, never booleans
    return isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) and v > 0


def is_complete_listing(row: Mapping[str, Any]) -> bool:
    """Port of isCompleteListing() in lib/listings/filters.ts: a price (sale or monthly rent), an area, not reclassified."""
    return (_positive(row.get("priceValue")) or _positive(row.get("rentMonthly"))) and _positive(row.get("areaValue")) and not row.get("reclassified")


def commercial_group_index(row: Mapping[str, Any]) -> int:
    """Commercial only. The site adds sortCompleteFirst (2026-11-29) between the RERA sort and the demotion, so the
    order is (tier, incomplete, no-RERA, feed order): 0 = first group ... 11 = last. `row` must be the sanitized row."""
    return demotion_tier(row) * 4 + (0 if is_complete_listing(row) else 2) + (0 if has_rera(row) else 1)


COMMERCIAL_TOP_GROUP = 11

TIEBREAK_BASE = 2_000_000_000
SNAPSHOT_BASE = 5 * 10**9  # snapshotted rows live in [SNAPSHOT_BASE, GROUP_SPAN), new rows in [1, SNAPSHOT_BASE)
SNAPSHOT_SPAN = GROUP_SPAN - SNAPSHOT_BASE - 1  # max feed_pos (about 5e9, far above any segment)


def tiebreak(first_seen_at: datetime | None) -> int:
    """OLDEST first_seen_at ranks higher. Missing => lowest. Used for projects only."""
    if not isinstance(first_seen_at, datetime):
        return 1
    return max(1, min(TIEBREAK_BASE - int(first_seen_at.timestamp()), GROUP_SPAN - 1))


def tiebreak_new(first_seen_at: datetime | None) -> int:
    """Rows without a feed snapshot: NEWEST first_seen_at first, always below every snapshotted row."""
    if not isinstance(first_seen_at, datetime):
        return 1
    return max(1, min(int(first_seen_at.timestamp()), SNAPSHOT_BASE - 1))


def tiebreak_snapshot(feed_pos: int) -> int:
    """Earlier feed position ranks higher; always >= SNAPSHOT_BASE."""
    return SNAPSHOT_BASE + SNAPSHOT_SPAN - max(0, min(int(feed_pos), SNAPSHOT_SPAN))


def listing_tiebreak(first_seen_at: datetime | None, feed_pos: int | None) -> int:
    return tiebreak_snapshot(feed_pos) if isinstance(feed_pos, int) and not isinstance(feed_pos, bool) else tiebreak_new(first_seen_at)


def rank_for_listing_row(
    row: Mapping[str, Any], first_seen_at: datetime | None, feed_pos: int | None = None, commercial: bool = False
) -> int:
    if commercial:  # twelve groups instead of six; commercial ranks are only ever compared inside the Commercial segment
        return (COMMERCIAL_TOP_GROUP - commercial_group_index(row)) * GROUP_SPAN + listing_tiebreak(first_seen_at, feed_pos)
    return (5 - group_index(row)) * GROUP_SPAN + listing_tiebreak(first_seen_at, feed_pos)


def rank_for_project_row(row: Mapping[str, Any], first_seen_at: datetime | None) -> int:
    """Projects: own-image projects first (exporter rule), then oldest first_seen_at."""
    group = 1 if has_valid_image(row.get("images")) else 0
    return (group + 1) * GROUP_SPAN + tiebreak(first_seen_at)


def site_order_key(row: Mapping[str, Any]) -> tuple[int, int]:
    """The (tier, no-RERA) key the site's stable sorts amount to."""
    return demotion_tier(row), 0 if has_rera(row) else 1


def group_of_rank(rank: int) -> int:
    """Inverse of rank_for_listing_row's group part: 0 = first group on the site."""
    return 5 - rank // GROUP_SPAN
