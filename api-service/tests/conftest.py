from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import feedfixtures as FX  # noqa: E402
FX.DECIMAL128 = False  # mongomock limitation; local-mongod tests use real Decimal128
from mongomock_async import make_db  # noqa: E402

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.readonly import ReadOnlyDatabase  # noqa: E402

SAMPLE = ROOT / "tests" / "fixtures" / "feed_sample.json"


@pytest.fixture(scope="session")
def sample() -> dict:
    return json.loads(SAMPLE.read_text(encoding="utf8"))


def test_settings(**over) -> Settings:
    base = Settings(median_native=False, rank_fallback=False, semaphore_wait_s=0.5)
    return replace(base, **over)


def populate(raw, sample, *, with_rank=True):
    props = []
    for key in ("sale", "rent", "commercial", "pg"):
        props += [FX.property_doc(r, with_rank=with_rank) for r in sample[key]]
    projs = [FX.project_doc(r, "residential", with_rank=with_rank) for r in sample["residential"]]
    projs += [FX.project_doc(r, "commercial", with_rank=with_rank) for r in sample["commercial_projects"]]
    raw["properties"].insert_many(props)
    raw["projects"].insert_many(projs)


@pytest.fixture
def make_client(sample):
    def factory(*, with_rank=True, delay=0.0, **settings_over):
        adb, raw = make_db(delay)
        populate(raw, sample, with_rank=with_rank)
        app = create_app(test_settings(**settings_over), ReadOnlyDatabase(adb))
        return TestClient(app, follow_redirects=True), adb, raw, app

    return factory


@pytest.fixture
def client(make_client):
    c, adb, raw, app = make_client()
    return c
