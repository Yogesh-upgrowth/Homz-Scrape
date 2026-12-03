"""Guarded MongoDB access: the only place the API talks to Mongo (spec 5.1 B).

Guarantees, enforced here and nowhere else so a route cannot forget them:
  * one reused client per function instance (module-level, lazily created),
  * small pool + short connect/select/socket timeouts,
  * `maxTimeMS` on EVERY find / aggregate / count,
  * a per-instance semaphore capping concurrent Mongo operations; a caller that
    cannot get a slot within `semaphore_wait_s` fails fast (503 BUSY) instead of
    queueing without bound,
  * read-only wrapper (`ReadOnlyClient`): no write method is even reachable.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Sequence

from app.config import Settings
from app.errors import ApiError
from app.readonly import ReadOnlyClient, ReadOnlyDatabase

log = logging.getLogger("homz.api.db")

PROPERTIES = "properties"
PROJECTS = "projects"

_client: Any = None  # one AsyncMongoClient per process / function instance


def get_client(settings: Settings) -> ReadOnlyClient:
    """Lazily create the single per-instance client, wrapped read-only."""
    global _client
    if _client is None:
        if not settings.mongodb_uri:
            raise ApiError(503, "UPSTREAM_UNAVAILABLE", "Database is not configured")
        from pymongo import AsyncMongoClient

        raw = AsyncMongoClient(
            settings.mongodb_uri,
            maxPoolSize=settings.max_pool_size,
            minPoolSize=0,
            maxIdleTimeMS=30_000,
            serverSelectionTimeoutMS=settings.server_selection_timeout_ms,
            connectTimeoutMS=settings.connect_timeout_ms,
            socketTimeoutMS=settings.socket_timeout_ms,
            waitQueueTimeoutMS=settings.server_selection_timeout_ms,
            tz_aware=True,
            appname="homz-api",
            retryWrites=False,  # we never write
        )
        _client = ReadOnlyClient(raw)
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        try:
            res = _client.close()
            if asyncio.iscoroutine(res):
                await res
        finally:
            _client = None


class Gateway:
    """Concurrency-capped, time-limited, read-only query runner."""

    def __init__(self, db: ReadOnlyDatabase, settings: Settings):
        self._db = db
        self.settings = settings
        self._sem = asyncio.Semaphore(settings.max_concurrent_queries)
        self.in_flight = 0
        self.peak_in_flight = 0
        self.rejected_busy = 0
        self.queries = 0

    # -- slot management ---------------------------------------------------
    async def _slot(self) -> None:
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=self.settings.semaphore_wait_s)
        except asyncio.TimeoutError:
            self.rejected_busy += 1
            raise ApiError(503, "BUSY", "Server is busy, retry shortly", retry_after=2) from None
        self.in_flight += 1
        self.queries += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)

    def _release(self) -> None:
        self.in_flight -= 1
        self._sem.release()

    async def _guard(self, make: Any) -> Any:
        await self._slot()
        try:
            return await make()
        except ApiError:
            raise
        except Exception as exc:  # map driver errors to stable API errors
            raise _map_error(exc) from exc
        finally:
            self._release()

    # -- operations ----------------------------------------------------------
    async def find_one(self, collection: str, flt: dict, projection: dict) -> dict | None:
        coll = self._db[collection]

        async def run() -> Any:
            return await coll.find_one(flt, projection, max_time_ms=self.settings.max_time_ms)

        return await self._guard(run)

    async def find(
        self,
        collection: str,
        flt: dict,
        projection: dict,
        *,
        sort: Sequence[tuple[str, int]] | None = None,
        skip: int = 0,
        limit: int = 20,
    ) -> list[dict]:
        coll = self._db[collection]

        async def run() -> Any:
            cur = coll.find(flt, projection, max_time_ms=self.settings.max_time_ms)
            if sort:
                cur = cur.sort(list(sort))
            if skip:
                cur = cur.skip(skip)
            cur = cur.limit(limit)
            return await cur.to_list(length=limit)

        return await self._guard(run)

    async def count(self, collection: str, flt: dict) -> int:
        coll = self._db[collection]

        async def run() -> Any:
            return await coll.count_documents(flt, maxTimeMS=self.settings.count_max_time_ms)

        return await self._guard(run)

    async def aggregate(self, collection: str, pipeline: list[dict], *, length: int = 5000) -> list[dict]:
        coll = self._db[collection]

        async def run() -> Any:
            cur = await coll.aggregate(pipeline, maxTimeMS=self.settings.max_time_ms)
            return await cur.to_list(length=length)

        return await self._guard(run)

    async def ping(self) -> bool:
        db = self._db

        async def run() -> Any:
            return await db.command("ping")

        await self._guard(run)
        return True


def _map_error(exc: Exception) -> ApiError:
    name = type(exc).__name__
    # pymongo.errors.ExecutionTimeout / WTimeoutError / NetworkTimeout / ServerSelectionTimeoutError ...
    if name in {"ExecutionTimeout", "NetworkTimeout"}:
        log.warning("mongo timeout: %s", name)
        return ApiError(503, "QUERY_TIMEOUT", "Query timed out", retry_after=5)
    if name in {"ServerSelectionTimeoutError", "AutoReconnect", "ConnectionFailure", "PyMongoError"} or (
        type(exc).__module__.startswith("pymongo")
    ):
        log.warning("mongo error: %s", name)
        return ApiError(503, "UPSTREAM_UNAVAILABLE", "Database unavailable", retry_after=5)
    log.exception("unexpected error in query")
    return ApiError(500, "INTERNAL_ERROR", "Internal error")
