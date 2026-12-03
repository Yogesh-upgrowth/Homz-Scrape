# VENDORED from src/homz/services/listings_feed.py by scripts/sync_vendor.py.
# DO NOT EDIT: change the original and re-run the script. Only import paths differ.
"""Category listing feeds — Sale / Rent / Pg / Commercial, per city.

Mirrors `feed.py`'s proven pattern (static export, no Mongo at request time)
but for the `properties` collection instead of `projects`: individual
listings, not builder-project pages. Categories map onto `ListingType`
values rather than the price-derived `is_commercial` flag, per a deliberate
product decision — "Commercial" is exactly `listing_type == "commercial"`,
and "Sale" is one dataset covering sale/resale/new_launch/project, with
Resale-vs-New-Launch left as a client-side filter (see `listingType` on each
record) rather than a separate top-level dataset.

Property-type and Resale/New-Launch filtering are both meant to happen
client-side over one pre-fetched category+city file — that is why every
record carries raw `priceValue`/`areaValue`/`bedrooms`/`propertyType`/
`listingType` fields alongside the display strings the legacy Projects feed
already has, not just formatted text.
"""

from __future__ import annotations

from typing import Any

from app.vendor.enums import ListingType
from app.vendor.schema import PropertyRecord
from app.vendor.rera_matching import rera_badge_status
from app.vendor.feed import (
    _STATUS_LABELS,
    CITY_KEYS,
    _about,
    _amenities,
    _iso,
    _landmarks,
    _location,
    _split_images,
    has_own_images,
    published_cities,
)
from app.vendor.freshness import feed_lifecycle, lifecycle_from_doc, removed_cutoff

CATEGORY_LISTING_TYPES: dict[str, frozenset[ListingType]] = {
    "Sale": frozenset(
        {ListingType.SALE, ListingType.RESALE, ListingType.NEW_LAUNCH, ListingType.PROJECT}
    ),
    "Rent": frozenset({ListingType.RENT}),
    "Pg": frozenset({ListingType.PG}),
    "Commercial": frozenset({ListingType.COMMERCIAL}),
}


def category_of(listing_type: ListingType) -> str | None:
    for name, types in CATEGORY_LISTING_TYPES.items():
        if listing_type in types:
            return name
    return None  # ListingType.UNKNOWN — withheld, not silently bucketed


def segment_name(city_key: str, category: str) -> str:
    """("ggn", "Rent") -> "ggnRentProperties"."""
    return f"{city_key}{category}Properties"


def all_segments() -> list[str]:
    return [segment_name(k, c) for k in CITY_KEYS.values() for c in CATEGORY_LISTING_TYPES]


def is_publishable(record: PropertyRecord) -> bool:
    """Same rationale as `feed.py`'s guard: skip cards with nothing to show."""
    return bool(
        record.price is not None
        or record.rent_monthly is not None
        or record.configuration
        or record.amenities
    )


def _possession(record: PropertyRecord) -> str:
    if record.possession_date:
        return record.possession_date.strftime("%b %Y")
    return _STATUS_LABELS.get(record.possession_status, "")


def _price_display(record: PropertyRecord) -> str:
    from app.vendor.parsing import format_price_inr

    if record.listing_type is ListingType.RENT:
        if record.rent_monthly is None:
            return "Price on Request"
        return f"{format_price_inr(record.rent_monthly)}/month"
    if record.price is None and record.price_max is None:
        return "Price on Request"
    if record.price is not None and record.price_max not in (None, record.price):
        return f"{format_price_inr(record.price)} - {format_price_inr(record.price_max)}"
    return format_price_inr(record.price if record.price is not None else record.price_max)


def to_listing_feed_record(record: PropertyRecord) -> dict[str, Any]:
    """One warehouse property in the shape a category+city feed file serves."""
    gallery, interior, master_plan = _split_images(record)
    is_rent = record.listing_type is ListingType.RENT
    # investment_score/risk_score/location_score/ai_summary are written
    # straight onto the Mongo document by the enrichment pipeline (homz
    # enrich scores / homz enrich property-summaries) — none of them are
    # part of PropertyRecord's schema, so load_properties() stashes them
    # here rather than threading a second parameter through every function
    # in this module just to carry four optional values.
    enrichment = record.raw.get("_enrichment", {})
    return {
        # Individual listings don't have unique titles the way projects do
        # (many units share "3 BHK Flat for Sale in Sector 60") — the
        # frontend needs this for stable detail-page routing/slugs.
        "id": record.natural_key,
        "title": record.title or record.project_name or "",
        "location": _location(record),
        "price": _price_display(record),
        "priceValue": None if is_rent else record.price,
        "rentMonthly": record.rent_monthly if is_rent else None,
        "size": f"{int(record.area_sqft)} sq.ft" if record.area_sqft else "",
        "areaValue": record.area_sqft,
        "configuration": record.configuration or "",
        "bedrooms": record.bedrooms,
        "propertyType": record.property_type.value,
        "listingType": record.listing_type.value,
        "isCommercial": record.is_commercial,
        "reraId": record.rera_number or "",
        # See rera_matching.rera_badge_status for what these mean and why a
        # bare reraId isn't enough (a correctly-shaped, real Project ID can
        # still be a lapsed/interim registration — confirmed: Ireo Skyon).
        "reraStatus": rera_badge_status(
            record.rera_number,
            valid_upto=enrichment.get("rera_valid_upto"),
            registered_with=enrichment.get("rera_registered_with"),
        ),
        "reraValidUpto": _iso(enrichment.get("rera_valid_upto")),
        "reraRegisteredWith": enrichment.get("rera_registered_with"),
        "reraCertificateUrl": enrichment.get("rera_certificate_url"),
        "projectStatus": _STATUS_LABELS.get(record.possession_status, ""),
        "possession": _possession(record),
        "builderDescription": record.builder_name or record.developer_name or "",
        "aboutProject": _about(record),
        "amenities": _amenities(record),
        "specifications": [{"heading": k, "value": v} for k, v in record.specifications.items()],
        "images": gallery,
        "interiorImages": interior,
        "masterPlan": master_plan,
        "landmarks": _landmarks(record),
        "listingUrl": record.listing_url,
        # firstSeenAt / lastSeenAt / removedAt, and `updatedAt` as the later of
        # the last scrape and the last portal sighting (see services/freshness).
        **feed_lifecycle(record.raw.get("_lifecycle", {}), record.scraped_at),
        # Free, deterministic scores (0-100) from `homz enrich scores` — no
        # LLM involved. None until enrichment has run for this record.
        "investmentScore": enrichment.get("investment_score"),
        "riskScore": enrichment.get("risk_score"),
        "locationScore": enrichment.get("location_score"),
        # One-time LLM-generated summary from `homz enrich property-summaries`
        # — generated once at enrichment time, not a live per-page-load call.
        "aiSummary": enrichment.get("ai_summary"),
    }


def build_response(
    segment: str, records: list[PropertyRecord], *, page: int = 1, limit: int = 500
) -> dict[str, Any]:
    """Same envelope as `feed.py`'s `build_response` — the front end reads both alike."""
    start = max(page - 1, 0) * limit
    window = records[start : start + limit]
    return {
        "success": True,
        "city": segment,
        "page": page,
        "limit": limit,
        "total": len(records),
        "results": [to_listing_feed_record(r) for r in window],
    }


def partition(
    records: list[PropertyRecord], *, publishable_only: bool = True
) -> tuple[dict[str, list[PropertyRecord]], int]:
    """Bucket warehouse properties into city+category segments.

    Returns the buckets and the number of records withheld (unknown listing
    type, no front-end city segment, or not publishable), mirroring
    `feed.py`'s `partition()`.
    """
    out: dict[str, list[PropertyRecord]] = {s: [] for s in all_segments()}
    cities = published_cities()
    withheld = 0
    for record in records:
        key = CITY_KEYS.get(record.location.city)
        if key is None:
            continue  # ghaziabad/sohna have no front-end segment
        if cities is not None and key not in cities:
            withheld += 1
            continue
        category = category_of(record.listing_type)
        if category is None:
            withheld += 1
            continue
        if publishable_only and not is_publishable(record):
            withheld += 1
            continue
        out[segment_name(key, category)].append(record)

    # Listings whose own images exist go first, so the ones still showing the
    # "images coming soon" placeholder land on the final pages rather than
    # being scattered through the catalogue. Stable within each group, so the
    # existing ordering is otherwise preserved.
    for bucket in out.values():
        bucket.sort(key=lambda r: not has_own_images(r))
    return out, withheld


# ---------------------------------------------------------------------------
# warehouse -> records
# ---------------------------------------------------------------------------

_PROPERTY_FIELDS = frozenset(PropertyRecord.model_fields)


def record_from_doc(doc: dict[str, Any]) -> PropertyRecord | None:
    from pydantic import ValidationError

    try:
        return PropertyRecord.model_validate({k: v for k, v in doc.items() if k in _PROPERTY_FIELDS})
    except ValidationError:
        return None


async def load_properties(db: Any) -> list[PropertyRecord]:
    """Every active, non-duplicate, categorizable property, newest first.

    Queried per (city, category) rather than one unfiltered scan, so each
    query hits the existing `ix_filter_primary` compound index
    (`city, listing_type, property_type, price` — `db/documents.py`) instead
    of pulling the whole collection into Python to group there. This runs
    once a day as part of `export feed`, not per frontend request.

    Unsorted, deliberately: a `scraped_at` sort isn't covered by that index,
    so Mongo falls back to an in-memory sort that exceeds its 32MB limit once
    a segment has more than a few thousand candidates — and partitioning
    doesn't care about order.
    """
    from app.vendor import shim_documents as D

    out: list[PropertyRecord] = []
    # Active listings, plus ones removed within the retention window: those
    # ship with `removedAt` set so the site can retire the page properly, then
    # drop out of the export once the window passes.
    cutoff = removed_cutoff()
    for city in CITY_KEYS:
        for types in CATEGORY_LISTING_TYPES.values():
            cursor = db[D.PROPERTIES].find(
                {
                    "city": city.value,
                    "listing_type": {"$in": [t.value for t in types]},
                    "$or": [
                        {"is_active": True},
                        {"is_active": False, "delisted_at": {"$gte": cutoff}},
                    ],
                    "canonical_id": None,
                }
            )
            async for doc in cursor:
                record = record_from_doc(doc)
                if record is not None:
                    # See the comment in to_listing_feed_record() — these
                    # fields live on the Mongo document, not the
                    # PropertyRecord schema, so record_from_doc() already
                    # dropped them by the time we get here.
                    record.raw["_enrichment"] = {
                        "investment_score": doc.get("investment_score"),
                        "risk_score": doc.get("risk_score"),
                        "location_score": doc.get("location_score"),
                        "ai_summary": doc.get("ai_summary"),
                        "rera_valid_upto": doc.get("rera_valid_upto"),
                        "rera_registered_with": doc.get("rera_registered_with"),
                        "rera_certificate_url": doc.get("rera_certificate_url"),
                    }
                    record.raw["_lifecycle"] = lifecycle_from_doc(doc)
                    out.append(record)
    return out
