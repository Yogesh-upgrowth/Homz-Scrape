"""Helpers shared by the scripts: connect read-only with sane retries, never print URIs."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.localenv import load_env_file, mask_uri  # noqa: E402
from app.readonly import ReadOnlyClient  # noqa: E402

AUTH_MARKERS = ("auth", "authentication failed", "bad auth")


def resolve_uri(cli_uri: str | None) -> str:
    if cli_uri:
        return cli_uri
    if not os.environ.get("HOMZ_MONGODB_URI"):
        load_env_file()
    uri = os.environ.get("HOMZ_MONGODB_URI", "")
    if not uri:
        raise SystemExit("No Mongo URI: set HOMZ_MONGODB_URI or pass --uri")
    return uri


def raw_client(uri: str, **kw: Any):
    from pymongo import MongoClient

    return MongoClient(uri, serverSelectionTimeoutMS=15000, connectTimeoutMS=15000, socketTimeoutMS=60000,
                       maxPoolSize=2, tz_aware=True, appname="homz-api-scripts", **kw)


def connect_readonly(uri: str, attempts: int = 3) -> tuple[ReadOnlyClient, str | None]:
    """(client, error). Retries network errors with backoff, stops at once on auth errors."""
    last = None
    for i in range(attempts):
        try:
            client = raw_client(uri)
            ro = ReadOnlyClient(client)
            ro["admin"].command("ping")
            return ro, None
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {mask_uri(str(exc))[:200]}"
            if any(m in str(exc).lower() for m in AUTH_MARKERS):
                break
            time.sleep(1.5 * (i + 1))
    return None, last  # type: ignore[return-value]
