"""Error type and the standard envelope helpers."""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


def ok(data: Any) -> dict[str, Any]:
    return {"success": True, "data": data}


def page(data: list[Any], *, page: int, limit: int, total: int) -> dict[str, Any]:
    return {
        "success": True,
        "data": data,
        "pagination": {
            "page": page,
            "limit": limit,
            "total": total,
            "hasNextPage": page * limit < total,
        },
    }


def err(code: str, message: str) -> dict[str, Any]:
    return {"success": False, "error": {"code": code, "message": message}}
