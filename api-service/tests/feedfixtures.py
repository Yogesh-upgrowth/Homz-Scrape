"""Reverse a feed row into a warehouse-shaped Mongo document.

Used for offline parity tests and local benchmarks: we cannot read Atlas, but we
do hold real exported feed rows. `row -> doc -> mapping.property_row(doc)` must
give the original row back; any row that does not round-trip is reported, never
silently dropped.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128

from app import rank as R
from app.vendor import feed as F
from app.vendor.enums import PossessionStatus

STATUS_REV = {label: status.value for status, label in F._STATUS_LABELS.items()}
_PRICE_RE = re.compile(r"^([\d,.]+)\s*(Cr|L)?(?:/month)?$")
UTC = timezone.utc


def parse_price(text: str | None) -> Decimal | None:
    if not text or text == "Price on Request":
        return None
    m = _PRICE_RE.match(text.strip())
    if not m:
        return None
    n = Decimal(m.group(1).replace(",", ""))
    return n * {"Cr": Decimal(10_000_000), "L": Decimal(100_000), None: Decimal(1)}[m.group(2)]


DECIMAL128 = True  # real Mongo stores money as Decimal128; mongomock cannot compare it


def _dec(v: Any) -> Any:
    if v is None:
        return None
    return Decimal128(str(v)) if DECIMAL128 else float(v)


def _dt(iso: str | None) -> datetime | None:
    if not iso:
        return None
    d = datetime.fromisoformat(iso)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _location(loc: str) -> dict[str, Any]:
    parts = [p.strip() for p in loc.split(",") if p.strip()]
    city = "gurgaon"
    if parts and parts[-1].lower() == "gurgaon":
        parts = parts[:-1]
    sector = sub = locality = None
    if parts:
        if parts[0].lower().startswith("sector"):
            sector = parts[0]
        else:
            sub = parts[0]
    if len(parts) > 1:
        locality = parts[1]
    return {"city": city, "sector": sector, "sub_locality": sub, "locality": locality, "raw": None}


def _images(row: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    gallery = [u for u in row.get("images", []) if R.COMING_SOON_IMAGE_HASH not in u]
    for i, u in enumerate(gallery):
        out.append({"url": f"https://portal.example/p/photo-{i}.jpg", "blob_url": u})
    for i, u in enumerate(row.get("interiorImages", [])):
        out.append({"url": f"https://portal.example/p/interior-{i}.jpg", "blob_url": u})
    mp = (row.get("masterPlan") or {}).get("image")
    if mp:
        out.append({"url": "https://portal.example/p/master-plan.jpg", "blob_url": mp})
    return out


def _landmarks(row: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for cat, items in (row.get("landmarks") or {}).items():
        for it in items:
            out.append({"category": cat, "name": it["name"], "raw_distance": it.get("distance") or None, "distance_km": None})
    return out


def _lifecycle(row: dict[str, Any]) -> dict[str, Any]:
    updated = _dt(row.get("updatedAt"))
    last = row.get("lastSeenAt")
    last_dt = updated if (updated and last == updated.date().isoformat()) else _dt(last)
    return {
        "scraped_at": updated,
        "last_seen_at": last_dt,
        "first_seen_at": _dt(row.get("firstSeenAt")),
        "is_active": True,
        "delisted_at": None,
    }


def _status(label: str) -> str:
    return STATUS_REV.get(label, PossessionStatus.UNKNOWN.value)


def property_doc(row: dict[str, Any], *, with_rank: bool = True, feed_pos: int | None = None) -> dict[str, Any]:
    source, source_id = row["id"].split(":", 1)
    is_rent = row["listingType"] == "rent"
    price_text = row["price"]
    price = None if is_rent else row["priceValue"]
    price_max = None
    if not is_rent and " - " in price_text:
        price_max = parse_price(price_text.split(" - ")[1])
    elif not is_rent and price is None:
        price_max = parse_price(price_text)  # display falls back to price_max when price is None
    loc = _location(row["location"])
    poss_label = row.get("possession") or ""
    poss_date = None
    if poss_label and poss_label not in STATUS_REV:
        try:
            poss_date = datetime.strptime(poss_label, "%b %Y").replace(tzinfo=UTC)
        except ValueError:
            pass
    doc: dict[str, Any] = {
        "_id": row["id"], "source": source, "source_id": source_id, "listing_url": row["listingUrl"],
        "title": row["title"] or None, "description": "\n\n".join(row["aboutProject"]) or None,
        "builder_name": row["builderDescription"] or None,
        "listing_type": row["listingType"], "property_type": row["propertyType"],
        "is_commercial": row["isCommercial"], "configuration": row["configuration"] or None,
        "bedrooms": row["bedrooms"], "price": _dec(price), "price_max": _dec(price_max),
        "rent_monthly": _dec(row["rentMonthly"]), "area_sqft": row["areaValue"],
        "location": loc, "city": "gurgaon", "sector": loc["sector"], "locality": loc["locality"],
        "possession_status": _status(row["projectStatus"]), "possession_date": poss_date,
        "rera_number": row["reraId"] or None,
        "rera_valid_upto": _dt(row["reraValidUpto"]), "rera_registered_with": row["reraRegisteredWith"],
        "rera_certificate_url": row["reraCertificateUrl"],
        "amenities": [a for g in row["amenities"] for a in g["amenities"]],
        "specifications": {s["heading"]: s["value"] for s in row["specifications"]},
        "images": _images(row), "landmarks": _landmarks(row),
        "investment_score": row["investmentScore"], "risk_score": row["riskScore"],
        "location_score": row["locationScore"], "ai_summary": row["aiSummary"],
        "canonical_id": None, "price_per_sqft": None,
        **_lifecycle(row),
    }
    if with_rank:
        doc["display_rank"] = R.rank_for_listing_row(row, doc["first_seen_at"] or doc["scraped_at"], feed_pos)
        if feed_pos is not None:
            doc["feed_pos"] = feed_pos
    return doc


def project_id_from_row(row: dict[str, Any]) -> str:
    m = re.search(r"/(\d+)/project", row["projectUrl"])
    return f"squareyards:{m.group(1)}" if m else "squareyards:" + re.sub(r"\W+", "-", row["projectTitle"]).lower()


def project_doc(row: dict[str, Any], kind: str, *, with_rank: bool = True) -> dict[str, Any]:
    pid = project_id_from_row(row)
    source, source_id = pid.split(":", 1)
    loc = _location(row["location"])
    price_text = row["price"]
    pmin = pmax = None
    if price_text != "Price on Request":
        if " - " in price_text:
            a, b = price_text.split(" - ")
            pmin, pmax = parse_price(a), parse_price(b)
        else:
            pmin = parse_price(price_text)
    configs = []
    for pl in row["priceList"]:
        configs.append({
            "configuration": pl["bhkType"],
            "area_sqft": float(pl["size"]) if pl["size"] else None,
            "price_display": pl["price"],
        })
    poss_label = row.get("possession") or ""
    poss_date = None
    if poss_label and poss_label not in STATUS_REV:
        try:
            poss_date = datetime.strptime(poss_label, "%b %Y").replace(tzinfo=UTC)
        except ValueError:
            pass
    units = row["numberOfUnits"]
    area = row["totalArea"].replace(" Acres", "") if row["totalArea"] else ""
    doc = {
        "_id": pid, "source": source, "source_id": source_id, "project_url": row["projectUrl"],
        "name": row["projectTitle"], "builder_name": row["builderDescription"] or None,
        "location": loc, "city": "gurgaon", "sector": loc["sector"],
        "status": _status(row["projectStatus"]), "possession_date": poss_date,
        "rera_number": row["reraId"] or None,
        "rera_valid_upto": _dt(row["reraValidUpto"]), "rera_registered_with": row["reraRegisteredWith"],
        "rera_certificate_url": row["reraCertificateUrl"],
        "price_min": _dec(pmin), "price_max": _dec(pmax),
        "total_units": int(units) if units else None,
        "project_area_acres": float(area) if area else None,
        "configurations": configs,
        "amenities": [a for g in row["amenities"] for a in g["amenities"]],
        "specifications": {s["heading"]: s["value"] for s in row["specifications"]},
        "landmarks": _landmarks(row), "construction_updates": row["recentUpdates"],
        "description": "\n\n".join(row["aboutProject"]) or None,
        "images": _images(row), "canonical_id": None,
        **_lifecycle(row),
    }
    if with_rank:
        doc["display_rank"] = R.rank_for_project_row(row, doc["first_seen_at"] or doc["scraped_at"])
        doc["feed_kind"] = kind
    return doc
