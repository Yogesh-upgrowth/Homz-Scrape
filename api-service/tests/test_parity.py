"""Record parity: feed row -> warehouse-shaped doc -> API mapping == original feed row."""

import pytest

import feedfixtures as FX
from app import mapping

MAX_UNRECONSTRUCTABLE = 0.0  # every sampled row must round-trip exactly


def diff(a, b):
    return [k for k in a if a[k] != b.get(k)]


@pytest.mark.parametrize("key", ["sale", "rent", "commercial", "pg"])
def test_property_rows_equal_feed_rows(sample, key):
    rows = sample[key]
    bad = []
    for r in rows:
        out = mapping.property_row(FX.property_doc(r))
        if out is None or diff(r, out) or set(out) != set(r):
            bad.append((r["id"], None if out is None else diff(r, out)))
    assert len(bad) <= max(0, int(len(rows) * MAX_UNRECONSTRUCTABLE)), bad


@pytest.mark.parametrize("key,kind", [("residential", "residential"), ("commercial_projects", "commercial")])
def test_project_rows_equal_feed_rows_plus_id(sample, key, kind):
    rows = sample[key]
    bad = []
    for r in rows:
        doc = FX.project_doc(r, kind)
        out = mapping.project_row(doc)
        if out is None:
            bad.append((r["projectTitle"], "none"))
            continue
        assert out["id"] == doc["_id"]
        rest = {k: v for k, v in out.items() if k != "id"}
        if rest != r:
            bad.append((r["projectTitle"], diff(r, rest)))
    assert len(bad) <= max(0, int(len(rows) * MAX_UNRECONSTRUCTABLE)), bad


def test_row_keys_are_exactly_the_feed_keys(sample):
    r = sample["sale"][0]
    out = mapping.property_row(FX.property_doc(r))
    assert list(out.keys()) == list(r.keys())  # same fields, same order


def test_projection_drops_heavy_fields():
    for bad in ("raw", "contact", "unit_configurations", "geo", "images.storage_key", "images.sha256", "content_hash"):
        assert bad not in mapping.PROPERTY_PROJECTION
    assert "images" not in mapping.PROPERTY_PROJECTION  # only dotted url/blob_url


def test_unpublishable_and_duplicate_are_not_rows(sample):
    d = FX.property_doc(sample["sale"][0])
    dup = {**d, "canonical_id": "other:1"}
    assert mapping.property_row(dup) is None
    empty = {**d, "price": None, "rent_monthly": None, "configuration": None, "amenities": []}
    assert mapping.property_row(empty) is None
