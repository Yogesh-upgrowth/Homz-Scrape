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
    tiebreak    = OLDEST first_seen_at first (2e9 - epoch seconds). The feed order the
                  site sorts from is Mongo natural (= insertion) order, which measured
                  99% non-decreasing in firstSeenAt on the live export, so oldest-first
                  is the closest doc-local stand-in; it is doc-local so one document can
                  be ranked without renumbering its neighbours.

0 means "not served": unpublishable rows (feed `is_publishable` false) and
duplicates (canonical_id set). The API lists only `display_rank > 0`.

Deliberate approximation (see DECISIONS_NEEDED.md): the site's inner order is the
exporter's Mongo natural order, which is not reproducible exactly; we use
oldest-first_seen_at. The six-group structure is exact and is verified against the site's TS logic by
scripts/check_rank_parity.py.
"""

from __future__ import annotations

import re
from datetime import datetime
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


TIEBREAK_BASE = 2_000_000_000


def tiebreak(first_seen_at: datetime | None) -> int:
    """Higher = earlier in the list: older first_seen_at ranks higher. Missing => lowest."""
    if not isinstance(first_seen_at, datetime):
        return 1
    return max(1, min(TIEBREAK_BASE - int(first_seen_at.timestamp()), GROUP_SPAN - 1))


def rank_for_listing_row(row: Mapping[str, Any], first_seen_at: datetime | None) -> int:
    return (5 - group_index(row)) * GROUP_SPAN + tiebreak(first_seen_at)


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
