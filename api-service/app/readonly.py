"""Read-only guard around a MongoDB client / database / collection.

HARD RULE: the API (and every verification script) may only *read*. This
wrapper is an allow-list, not a deny-list: any attribute that is not
explicitly listed raises `ReadOnlyViolation`, so a new pymongo write method
can never slip through by being absent from a blocklist.

Allowed:
  collection : find, find_one, aggregate (no $out / $merge anywhere in the
               pipeline, including nested $lookup/$facet/$unionWith),
               count_documents, estimated_document_count, name
  database   : db['name'] collection access, command() for
               hello / ping / isMaster / explain (explain of find / aggregate /
               count / distinct only, never of a write or of $out/$merge)
  client     : __getitem__ / get_database, close()

Works for both sync pymongo and the async pymongo API: the guard runs before
delegation and passes the (possibly awaitable) result straight through.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

ALLOWED_COLLECTION_METHODS = frozenset(
    {"find", "find_one", "aggregate", "count_documents", "estimated_document_count"}
)
ALLOWED_COMMANDS = frozenset({"hello", "ping", "ismaster", "explain"})
ALLOWED_EXPLAIN_TARGETS = frozenset({"find", "aggregate", "count", "distinct"})
FORBIDDEN_STAGES = frozenset({"$out", "$merge"})


class ReadOnlyViolation(Exception):
    """Raised when code attempts any operation outside the read-only allow-list."""


def _scan_pipeline(pipeline: Any, path: str = "pipeline") -> None:
    """Reject $out / $merge at any depth (nested pipelines, $facet, $lookup...)."""
    if isinstance(pipeline, Mapping):
        for key, value in pipeline.items():
            if isinstance(key, str) and key in FORBIDDEN_STAGES:
                raise ReadOnlyViolation(f"{key} is a write stage and is forbidden ({path})")
            _scan_pipeline(value, f"{path}.{key}")
    elif isinstance(pipeline, (list, tuple)):
        for i, item in enumerate(pipeline):
            _scan_pipeline(item, f"{path}[{i}]")


def check_command(command: Any, kwargs: Mapping[str, Any] | None = None) -> str:
    """Validate a db.command() invocation; return the normalised command name."""
    if isinstance(command, str):
        name = command
        body: Mapping[str, Any] = dict(kwargs or {})
    elif isinstance(command, Mapping) and command:
        name = next(iter(command))
        body = command
    else:
        raise ReadOnlyViolation("unrecognised command form")
    lowered = str(name).lower()
    if lowered not in ALLOWED_COMMANDS:
        raise ReadOnlyViolation(f"command {name!r} is not in the read-only allow-list")
    if lowered == "explain":
        target = body.get("explain")
        if not isinstance(target, Mapping) or not target:
            raise ReadOnlyViolation("explain requires a command document")
        inner = str(next(iter(target))).lower()
        if inner not in ALLOWED_EXPLAIN_TARGETS:
            raise ReadOnlyViolation(f"explain of {inner!r} is not allowed")
        _scan_pipeline(target, "explain")
    return lowered


class ReadOnlyCollection:
    __slots__ = ("_c",)

    def __init__(self, collection: Any):
        object.__setattr__(self, "_c", collection)

    def find(self, *args: Any, **kwargs: Any) -> Any:
        return self._c.find(*args, **kwargs)

    def find_one(self, *args: Any, **kwargs: Any) -> Any:
        return self._c.find_one(*args, **kwargs)

    def aggregate(self, pipeline: Iterable[Any], *args: Any, **kwargs: Any) -> Any:
        pipeline = list(pipeline)
        _scan_pipeline(pipeline)
        return self._c.aggregate(pipeline, *args, **kwargs)

    def count_documents(self, *args: Any, **kwargs: Any) -> Any:
        return self._c.count_documents(*args, **kwargs)

    def estimated_document_count(self, *args: Any, **kwargs: Any) -> Any:
        return self._c.estimated_document_count(*args, **kwargs)

    @property
    def name(self) -> str:
        return self._c.name

    def __getattr__(self, item: str) -> Any:
        raise ReadOnlyViolation(f"collection.{item} is not allowed (read-only wrapper)")

    def __setattr__(self, key: str, value: Any) -> None:
        raise ReadOnlyViolation("read-only wrapper cannot be mutated")

    def __getitem__(self, item: str) -> Any:
        raise ReadOnlyViolation("sub-collection access is not allowed")


class ReadOnlyDatabase:
    __slots__ = ("_d",)

    def __init__(self, database: Any):
        object.__setattr__(self, "_d", database)

    def command(self, command: Any, *args: Any, **kwargs: Any) -> Any:
        check_command(command, kwargs)
        return self._d.command(command, *args, **kwargs)

    def __getitem__(self, name: str) -> ReadOnlyCollection:
        return ReadOnlyCollection(self._d[name])

    def __getattr__(self, item: str) -> Any:
        # Attribute-style collection access (db.properties) is deliberately NOT
        # supported: it would make db.drop_collection look like a collection.
        raise ReadOnlyViolation(f"database.{item} is not allowed (use db['name'] for a collection)")

    def __setattr__(self, key: str, value: Any) -> None:
        raise ReadOnlyViolation("read-only wrapper cannot be mutated")


class ReadOnlyClient:
    __slots__ = ("_cl",)

    def __init__(self, client: Any):
        object.__setattr__(self, "_cl", client)

    def __getitem__(self, name: str) -> ReadOnlyDatabase:
        return ReadOnlyDatabase(self._cl[name])

    def get_database(self, name: str) -> ReadOnlyDatabase:
        return ReadOnlyDatabase(self._cl[name])

    def close(self) -> Any:
        return self._cl.close()

    def __getattr__(self, item: str) -> Any:
        raise ReadOnlyViolation(f"client.{item} is not allowed (read-only wrapper)")

    def __setattr__(self, key: str, value: Any) -> None:
        raise ReadOnlyViolation("read-only wrapper cannot be mutated")
