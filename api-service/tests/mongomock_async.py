"""Tiny async facade over mongomock so the API's async Gateway runs offline.

It mimics only what the Gateway calls (find/sort/skip/limit/to_list, find_one,
count_documents, aggregate, command) and records every call's kwargs so tests
can assert that `maxTimeMS` is on every query.
"""

from __future__ import annotations

import asyncio
from typing import Any

import mongomock


class AsyncCursor:
    def __init__(self, cursor: Any):
        self._c = cursor

    def sort(self, spec: list[tuple[str, int]]) -> "AsyncCursor":
        self._c = self._c.sort(spec)
        return self

    def skip(self, n: int) -> "AsyncCursor":
        self._c = self._c.skip(n)
        return self

    def limit(self, n: int) -> "AsyncCursor":
        self._c = self._c.limit(n)
        return self

    async def to_list(self, length: int | None = None) -> list[dict]:
        await asyncio.sleep(0)
        return list(self._c)


class AsyncCollection:
    def __init__(self, coll: Any, calls: list[dict], delay: float = 0.0):
        self._coll = coll
        self.calls = calls
        self.delay = delay
        self.name = coll.name

    def _rec(self, op: str, **kw: Any) -> None:
        self.calls.append({"op": op, "collection": self.name, **kw})

    def find(self, flt: dict | None = None, projection: dict | None = None, **kw: Any) -> AsyncCursor:
        self._rec("find", filter=flt, projection=projection, kwargs=dict(kw))
        kw.pop("max_time_ms", None)  # mongomock does not implement it; recorded above
        return AsyncCursor(self._coll.find(flt, projection, **kw))

    async def find_one(self, flt: dict | None = None, projection: dict | None = None, **kw: Any) -> Any:
        self._rec("find_one", filter=flt, projection=projection, kwargs=dict(kw))
        kw.pop("max_time_ms", None)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self._coll.find_one(flt, projection, **kw)

    async def count_documents(self, flt: dict, **kw: Any) -> int:
        self._rec("count_documents", filter=flt, kwargs=dict(kw))
        kw.pop("maxTimeMS", None)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self._coll.count_documents(flt, **kw)

    async def aggregate(self, pipeline: list[dict], **kw: Any) -> AsyncCursor:
        self._rec("aggregate", pipeline=pipeline, kwargs=dict(kw))
        kw.pop("maxTimeMS", None)
        return AsyncCursor(self._coll.aggregate(pipeline, **kw))

    async def estimated_document_count(self) -> int:
        return self._coll.estimated_document_count()


class AsyncDatabase:
    def __init__(self, db: Any, delay: float = 0.0):
        self._db = db
        self.calls: list[dict] = []
        self.delay = delay

    def __getitem__(self, name: str) -> AsyncCollection:
        return AsyncCollection(self._db[name], self.calls, self.delay)

    async def command(self, cmd: Any, *a: Any, **kw: Any) -> dict:
        self.calls.append({"op": "command", "command": cmd})
        return {"ok": 1}


def make_db(delay: float = 0.0) -> tuple[AsyncDatabase, Any]:
    client = mongomock.MongoClient()
    raw = client["homz"]
    return AsyncDatabase(raw, delay), raw
