"""Runtime configuration (env vars). Guardrail defaults follow spec section 5.1."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    mongodb_uri: str = ""
    database: str = "homz"
    # --- guardrails (spec 5.1) ---
    max_pool_size: int = 5
    max_concurrent_queries: int = 4  # semaphore, per instance
    max_time_ms: int = 4000  # hard Mongo-side limit on every query
    count_max_time_ms: int = 3000
    server_selection_timeout_ms: int = 3000
    connect_timeout_ms: int = 3000
    socket_timeout_ms: int = 6000
    semaphore_wait_s: float = 3.0  # waiting longer than this => 503, never queue forever
    max_page_size: int = 50
    export_max_page_size: int = 200  # /export endpoints: full rows, for the site's segment-shaped consumers
    default_page_size: int = 20
    max_skip: int = 50_000
    sitemap_page_size: int = 5000
    # --- catalogue ---
    published_cities: tuple[str, ...] = ("gurgaon",)
    # --- caching ---
    cache_control: str = "s-maxage=86400, stale-while-revalidate=604800"
    # --- ordering ---
    # When documents have no stored display_rank yet, compute order in Python
    # over a bounded candidate set. Off in production by default: it is a
    # migration/test aid, not a serving path.
    rank_fallback: bool = False
    rank_fallback_cap: int = 6000
    median_native: bool = True  # $median needs MongoDB 7.0+ (Atlas Flex is 8.0)
    # Browser-side fetches (later): allow-list of origins (API_CORS_ORIGINS, comma separated). Empty = no CORS headers.
    cors_origins: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> "Settings":
        cities = os.environ.get("HOMZ_PUBLISHED_CITIES", "gurgaon")
        return cls(
            mongodb_uri=os.environ.get("HOMZ_MONGODB_URI", ""),
            database=os.environ.get("HOMZ_MONGODB_DATABASE", "homz"),
            max_pool_size=_int("API_MAX_POOL_SIZE", 5),
            max_concurrent_queries=_int("API_MAX_CONCURRENT_QUERIES", 4),
            max_time_ms=_int("API_MAX_TIME_MS", 4000),
            count_max_time_ms=_int("API_COUNT_MAX_TIME_MS", 3000),
            server_selection_timeout_ms=_int("API_SERVER_SELECTION_TIMEOUT_MS", 3000),
            connect_timeout_ms=_int("API_CONNECT_TIMEOUT_MS", 3000),
            socket_timeout_ms=_int("API_SOCKET_TIMEOUT_MS", 6000),
            semaphore_wait_s=float(os.environ.get("API_SEMAPHORE_WAIT_S", 3.0)),
            max_page_size=_int("API_MAX_PAGE_SIZE", 50),
            export_max_page_size=_int("API_EXPORT_MAX_PAGE_SIZE", 200),
            default_page_size=_int("API_DEFAULT_PAGE_SIZE", 20),
            max_skip=_int("API_MAX_SKIP", 50_000),
            sitemap_page_size=_int("API_SITEMAP_PAGE_SIZE", 5000),
            published_cities=tuple(c.strip() for c in cities.split(",") if c.strip()),
            cache_control=os.environ.get(
                "API_CACHE_CONTROL", "s-maxage=86400, stale-while-revalidate=604800"
            ),
            rank_fallback=_bool("API_RANK_FALLBACK", False),
            rank_fallback_cap=_int("API_RANK_FALLBACK_CAP", 6000),
            median_native=_bool("API_MEDIAN_NATIVE", True),
            cors_origins=tuple(o.strip() for o in os.environ.get("API_CORS_ORIGINS", "").split(",") if o.strip()),
        )
