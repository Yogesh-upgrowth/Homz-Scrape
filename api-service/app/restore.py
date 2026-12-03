"""Restore degraded Atlas content from the feed row the site serves today (pure functions, no I/O).

Used by scripts/repair_from_feed.py. For one stored document and the feed row that the site renders, it
works out which stored fields must be $set so that the exporter-equivalent row of the document equals the
feed row on every CONTENT field. Freshness fields (firstSeenAt / lastSeenAt / removedAt / updatedAt) and all
lifecycle fields (first_seen_at, last_seen_at, scraped_at, is_active, delisted_at, ...) are never touched.

The feed row -> document mapping is the existing inverse used by the offline parity tests
(tests/feedfixtures.py). Every plan is VERIFIED: the patched document is pushed through the real exporter
mapping (app.mapping) and must reproduce the feed row; otherwise the plan is reported as unverified and is
never written.
"""

from __future__ import annotations

import copy
import importlib.util
import json
from decimal import Decimal
from datetime import datetime
from pathlib import Path
from typing import Any

from app import mapping
from app import rank as _R
from app.vendor import feed as F

# the exporter's coming-soon placeholder hash (fixtures drop it from galleries too)
F_PLACEHOLDER = _R.COMING_SOON_IMAGE_HASH
FRESHNESS = frozenset({"firstSeenAt", "lastSeenAt", "removedAt", "updatedAt"})
RERA = ["rera_number", "rera_valid_upto", "rera_registered_with", "rera_certificate_url"]
LOC = ["location.sector", "location.sub_locality", "location.locality", "sector", "locality"]
POSS_P = ["possession_status", "possession_date"]

PROPERTY_PATHS: dict[str, list[str]] = {
    "title": ["title"], "price": ["price", "price_max"], "priceValue": ["price", "price_max"],
    "rentMonthly": ["rent_monthly"], "size": ["area_sqft"], "areaValue": ["area_sqft"],
    "configuration": ["configuration"], "bedrooms": ["bedrooms"], "propertyType": ["property_type"],
    "listingType": ["listing_type"], "isCommercial": ["is_commercial"],
    "reraId": RERA, "reraStatus": RERA, "reraValidUpto": RERA, "reraRegisteredWith": RERA, "reraCertificateUrl": RERA,
    "projectStatus": POSS_P, "possession": POSS_P, "builderDescription": ["builder_name"],
    "aboutProject": ["description"], "amenities": ["amenities"], "specifications": ["specifications"],
    "images": ["images"], "interiorImages": ["images"], "masterPlan": ["images"], "landmarks": ["landmarks"],
    "listingUrl": ["listing_url"], "location": LOC,
    "investmentScore": ["investment_score"], "riskScore": ["risk_score"], "locationScore": ["location_score"],
    "aiSummary": ["ai_summary"],
}
PROJECT_PATHS: dict[str, list[str]] = {
    "projectTitle": ["name"], "location": LOC[:3] + ["sector"], "price": ["price_min", "price_max"],
    "size": ["configurations"], "BHKType": ["configurations"], "priceList": ["configurations"], "flats": ["configurations"],
    "reraId": RERA, "reraStatus": RERA, "reraValidUpto": RERA, "reraRegisteredWith": RERA, "reraCertificateUrl": RERA,
    "projectStatus": ["status", "possession_date"], "possession": ["status", "possession_date"],
    "numberOfUnits": ["total_units"], "totalArea": ["project_area_acres"], "builderDescription": ["builder_name"],
    "aboutProject": ["description"], "amenities": ["amenities"], "specifications": ["specifications"],
    "landmarks": ["landmarks"], "recentUpdates": ["construction_updates"], "images": ["images"],
    "interiorImages": ["images"], "masterPlan": ["images"], "projectUrl": ["project_url"],
}

_FX = None


def fixtures():
    """tests/feedfixtures.py (the feed row -> document inverse), loaded by path."""
    global _FX
    if _FX is None:
        path = Path(__file__).resolve().parents[1] / "tests" / "feedfixtures.py"
        spec = importlib.util.spec_from_file_location("feedfixtures_restore", path)
        mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        _FX = mod
    return _FX


def norm(x: Any) -> Any:
    def default(o: Any) -> Any:
        if isinstance(o, Decimal):
            return float(o)
        if isinstance(o, datetime):
            return o.isoformat()
        return str(o)

    return json.loads(json.dumps(x, default=default, sort_keys=True))


def content_diff(feed_row: dict[str, Any], row: dict[str, Any], ignore: tuple[str, ...] = ()) -> dict[str, tuple[Any, Any]]:
    out = {}
    for k in set(feed_row) | set(row):
        if k in FRESHNESS or k in ignore:
            continue
        if norm(feed_row.get(k)) != norm(row.get(k)):
            out[k] = (feed_row.get(k), row.get(k))
    return out


def _get(doc: dict[str, Any], path: str) -> Any:
    cur: Any = doc
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set(doc: dict[str, Any], path: str, value: Any) -> None:
    cur = doc
    parts = path.split(".")
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = value


def apply_patch(doc: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    for path, value in patch.items():
        _set(out, path, value)
    return out


def _images_patch(doc: dict[str, Any], feed_row: dict[str, Any], fx_doc: dict[str, Any], *, kind: str) -> list[dict[str, Any]]:
    """Image records for the feed's gallery / interior / master plan, in feed order.

    A stored record is reused when it already carries the same blob_url (keeps portal url, caption, hashes);
    otherwise a minimal record is created. The portal `url` of a created record is a `feed-restore://` marker
    (the original portal URL is not recoverable from the feed, and the site never serves it): the exporter
    classifies interior / master-plan images on that url, so the marker carries the role.
    """
    existing: dict[str, dict[str, Any]] = {}
    for img in doc.get("images") or []:
        b = img.get("blob_url")
        if b and b not in existing:
            existing[b] = img
    wanted: list[tuple[str, str]] = [(u, "gallery") for u in feed_row.get("images", []) if F_PLACEHOLDER not in u]
    wanted += [(u, "interior") for u in feed_row.get("interiorImages", [])]
    mp = (feed_row.get("masterPlan") or {}).get("image")
    if mp:
        wanted.append((mp, "master-plan"))

    def build(reuse: bool) -> list[dict[str, Any]]:
        out = []
        for i, (blob, role) in enumerate(wanted):
            if reuse and blob in existing:
                out.append(existing[blob])
            else:
                out.append({"url": f"feed-restore://{role}/{i}", "blob_url": blob})
        return out

    return build(True), build(False)  # type: ignore[return-value]


def _row_of(kind: str, doc: dict[str, Any]) -> dict[str, Any] | None:
    if kind == "property":
        return mapping.property_row(doc, require_publishable=False)
    row = mapping.project_row(doc, require_publishable=False)
    return {k: v for k, v in row.items() if k != "id"} if row else None


def plan(kind: str, doc: dict[str, Any], feed_row: dict[str, Any]) -> dict[str, Any] | None:
    """None when the document already equals the feed row on every content field; else
    {"patch": {path: value}, "fields": [row fields that differed], "verified": bool, "left": {...}}.

    kind is "property" or "project". `doc` may be the mapping projection (it carries every field read here).
    """
    row = _row_of(kind, doc)
    if row is None:
        return {"patch": {}, "fields": [], "verified": False, "left": {"<row>": "unmappable"}}
    diff = content_diff(feed_row, row)
    if not diff:
        return None
    fx = fixtures()
    fx_doc = fx.property_doc(feed_row, with_rank=False) if kind == "property" else fx.project_doc(feed_row, "residential", with_rank=False)
    table = PROPERTY_PATHS if kind == "property" else PROJECT_PATHS
    paths: list[str] = []
    for field in diff:
        for p in table.get(field, []):
            if p not in paths:
                paths.append(p)
    unmapped = [f for f in diff if f not in table]
    patch: dict[str, Any] = {}
    for p in paths:
        if p == "images":
            continue
        val = _get(fx_doc, p)
        if p in ("sector", "locality") and not val:
            continue  # never blank a denormalised string
        patch[p] = val
    if "images" in paths:
        reuse, fresh = _images_patch(doc, feed_row, fx_doc, kind=kind)
        for cand in (reuse, fresh):
            trial = apply_patch(doc, {**patch, "images": cand})
            r2 = _row_of(kind, trial)
            if r2 and not any(k in ("images", "interiorImages", "masterPlan") for k in content_diff(feed_row, r2)):
                patch["images"] = cand
                break
        else:
            patch["images"] = fresh
    after = _row_of(kind, apply_patch(doc, patch))
    left = content_diff(feed_row, after) if after else {"<row>": "unmappable after patch"}
    return {
        "patch": patch,
        "fields": sorted(diff),
        "verified": not left and not unmapped,
        "left": {k: [str(v[0])[:120], str(v[1])[:120]] for k, v in left.items()} | {f: "no mapping" for f in unmapped},
    }
