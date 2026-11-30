"""Mongo document -> the exact feed row the site reads today.

The heavy lifting is the *vendored, unmodified* exporter transformer
(`app.vendor.listings_feed.to_listing_feed_record` / `app.vendor.feed.to_feed_record`),
so the API row and the feed row cannot drift (spec 4.1). This module only:

  * defines minimal projections (never the whole ~8 KB document),
  * decodes BSON leftovers (Decimal128) the same way the scraper's codec does,
  * stashes enrichment / lifecycle fields exactly like `load_properties()` /
    `load_projects()` do,
  * applies the feed's own publish rule (`is_publishable`), and
  * derives cards from the full row.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128

from app.vendor import feed as F
from app.vendor import listings_feed as LF
from app.vendor.freshness import lifecycle_from_doc

# --------------------------------------------------------------------------
# projections
# --------------------------------------------------------------------------

_LIFECYCLE = ("first_seen_at", "created_at", "last_seen_at", "is_active", "delisted_at", "scraped_at")
_GUARD = ("canonical_id", "display_rank", "feed_kind")

PROPERTY_PROJECTION: dict[str, int] = {
    **{k: 1 for k in (
        "source", "source_id", "listing_url", "title", "description", "project_name",
        "builder_name", "developer_name", "listing_type", "property_type", "is_commercial",
        "configuration", "bedrooms", "price", "price_max", "rent_monthly", "area_sqft",
        "location", "possession_status", "possession_date", "rera_number", "amenities",
        "specifications", "landmarks",
        # enrichment stash (load_properties)
        "investment_score", "risk_score", "location_score", "ai_summary",
        "rera_valid_upto", "rera_registered_with", "rera_certificate_url",
    )},
    "images.url": 1, "images.blob_url": 1,  # not storage_key / sha256 / property_key ...
    **{k: 1 for k in _LIFECYCLE},
    **{k: 1 for k in _GUARD},
}

PROJECT_PROJECTION: dict[str, int] = {
    **{k: 1 for k in (
        "source", "source_id", "project_url", "name", "builder_name", "location", "status",
        "possession_date", "rera_number", "price_min", "price_max", "total_units",
        "project_area_acres", "configurations", "amenities", "specifications", "landmarks",
        "construction_updates", "description", "rera_valid_upto", "rera_registered_with",
        "rera_certificate_url",
    )},
    "images.url": 1, "images.blob_url": 1,
    **{k: 1 for k in _LIFECYCLE},
    **{k: 1 for k in _GUARD},
}

# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def decode_bson(value: Any) -> Any:
    """Decimal128 -> Decimal, naive datetime -> UTC (mirrors db/codecs.CODEC_OPTIONS)."""
    if isinstance(value, Decimal128):
        return value.to_decimal()
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, dict):
        return {k: decode_bson(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode_bson(v) for v in value]
    return value


def _stash_property(record: Any, doc: dict[str, Any]) -> None:
    record.raw["_enrichment"] = {
        "investment_score": _num(doc.get("investment_score")),
        "risk_score": _num(doc.get("risk_score")),
        "location_score": _num(doc.get("location_score")),
        "ai_summary": doc.get("ai_summary"),
        "rera_valid_upto": doc.get("rera_valid_upto"),
        "rera_registered_with": doc.get("rera_registered_with"),
        "rera_certificate_url": doc.get("rera_certificate_url"),
    }
    record.raw["_lifecycle"] = lifecycle_from_doc(doc)


def _num(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v


# --------------------------------------------------------------------------
# rows
# --------------------------------------------------------------------------


def property_row(doc: dict[str, Any], *, require_publishable: bool = True) -> dict[str, Any] | None:
    """The feed row for one properties document, or None when the feed would not carry it."""
    doc = decode_bson(doc)
    if doc.get("canonical_id") is not None:
        return None
    record = LF.record_from_doc(doc)
    if record is None:
        return None
    if require_publishable and not LF.is_publishable(record):
        return None
    _stash_property(record, doc)
    return LF.to_listing_feed_record(record)


def property_category(doc: dict[str, Any]) -> str | None:
    """'Sale' | 'Rent' | 'Pg' | 'Commercial' from the stored listing_type."""
    try:
        return LF.category_of(LF.ListingType(doc.get("listing_type")))
    except ValueError:
        return None


def project_record(doc: dict[str, Any]) -> Any:
    doc = decode_bson(doc)
    record = F.record_from_doc(doc)
    if record is None:
        return None
    record.raw["_enrichment"] = {
        "rera_valid_upto": doc.get("rera_valid_upto"),
        "rera_registered_with": doc.get("rera_registered_with"),
        "rera_certificate_url": doc.get("rera_certificate_url"),
    }
    record.raw["_lifecycle"] = lifecycle_from_doc(doc)
    return record


def project_kind(record: Any) -> str:
    return "commercial" if F._is_commercial(record) else "residential"


def project_row(doc: dict[str, Any], *, require_publishable: bool = True) -> dict[str, Any] | None:
    """Feed row for a project. `id` is added (the legacy feed row has none, but a
    by-id API needs it; additive, see DECISIONS_NEEDED.md)."""
    record = project_record(doc)
    if record is None:
        return None
    if require_publishable and not F.is_publishable(record):
        return None
    row = F.to_feed_record(record)
    return {"id": record.natural_key, **row}


# --------------------------------------------------------------------------
# cards (lists)
# --------------------------------------------------------------------------


def property_card(row: dict[str, Any]) -> dict[str, Any]:
    images = row.get("images") or []
    return {
        "id": row["id"],
        "title": row["title"],  # + id = the site's slug inputs (slugForProperty)
        "price": row["price"],
        "priceValue": row["priceValue"],
        "rentMonthly": row["rentMonthly"],
        "location": row["location"],
        "bedrooms": row["bedrooms"],
        "propertyType": row["propertyType"],
        "areaValue": row["areaValue"],
        "image": images[0] if images else None,
        "reraStatus": row["reraStatus"],
    }


def project_card(row: dict[str, Any]) -> dict[str, Any]:
    images = row.get("images") or []
    return {
        "id": row["id"],
        "projectTitle": row["projectTitle"],  # slug input
        "price": row["price"],
        "location": row["location"],
        "BHKType": row["BHKType"],
        "size": row["size"],
        "projectStatus": row["projectStatus"],
        "possession": row["possession"],
        "image": images[0] if images else None,
        "reraStatus": row["reraStatus"],
    }
