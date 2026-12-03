"""Minimal stand-in for `homz.settings` (the scraper's full settings pull in heavy deps).

Only the two fields the vendored exporter reads are provided, from env vars of
the same names the scraper uses, so behaviour matches the exporter's.
"""

from __future__ import annotations

import os


def _csv(name: str, default: str) -> list[str]:
    return [p.strip() for p in os.environ.get(name, default).split(",") if p.strip()]


class _Settings:
    @property
    def placeholder_path(self) -> str:
        return os.environ.get("HOMZ_PLACEHOLDER_PATH", "")

    @property
    def feed_cities(self) -> list[str]:
        return _csv("HOMZ_FEED_CITIES", "ggn")


settings = _Settings()
