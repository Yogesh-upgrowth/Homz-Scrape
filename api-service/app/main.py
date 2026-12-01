"""homz-api FastAPI application (spec section 4)."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import errors
from app.catalog import Catalog
from app.sitecatalog import KEY_RE, MAX_IDS, SiteCatalog
from app.siteplan import filterkeys as FK
from app.config import Settings
from app.db import Gateway, get_client
from app.errors import ApiError
from app.params import (
    CATEGORY_SLUGS,
    KIND_SLUGS,
    canonical_query,
    parse_project_query,
    parse_property_query,
)
from app.readonly import ReadOnlyDatabase

log = logging.getLogger("homz.api")


def _json_default(value: Any) -> Any:
    """Same conversions as the exporter's `_default` (Decimal -> float, datetime -> iso)."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"not JSON serializable: {type(value)!r}")


class FeedJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return json.dumps(content, ensure_ascii=True, allow_nan=False, separators=(",", ":"), default=_json_default).encode()

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_.\-]{0,119}$")
SITEMAP_KINDS = {*CATEGORY_SLUGS, "project-residential", "project-commercial"}
ERROR_CACHE = "public, s-maxage=60"


def create_app(settings: Settings | None = None, db: ReadOnlyDatabase | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="homz-api", version="1.0.0", docs_url="/v1/docs", openapi_url="/v1/openapi.json")
    app.state.settings = settings
    app.state._db = db
    app.state._catalog = None

    def catalog() -> Catalog:
        if app.state._catalog is None:
            database = app.state._db
            if database is None:
                database = get_client(settings)[settings.database]
            app.state._catalog = Catalog(Gateway(database, settings), settings)
        return app.state._catalog

    app.state.catalog = catalog
    app.state._site = None

    def site() -> SiteCatalog:
        if app.state._site is None:
            app.state._site = SiteCatalog(catalog().gw, settings)
        return app.state._site

    if settings.cors_origins:  # browser-side fetches (later); off unless API_CORS_ORIGINS is set
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware, allow_origins=list(settings.cors_origins), allow_methods=["GET"],
            allow_headers=["*"], max_age=86400,
        )

    def cached(payload: Any, tags: list[str], *, status: int = 200, extra: dict[str, str] | None = None) -> JSONResponse:
        headers = {"Cache-Control": settings.cache_control, "Vercel-Cache-Tag": ",".join(tags)}
        if extra:
            headers.update(extra)
        return FeedJSONResponse(payload, status_code=status, headers=headers)

    def check_category(category: str) -> None:
        if category not in CATEGORY_SLUGS:
            raise ApiError(404, "NOT_FOUND", "Unknown category")

    def check_kind(kind: str) -> None:
        if kind not in KIND_SLUGS:
            raise ApiError(404, "NOT_FOUND", "Unknown project kind")

    def only_params(request: Request, *allowed: str) -> None:
        extra = sorted(set(request.query_params) - set(allowed))
        if extra:
            raise ApiError(400, "INVALID_PARAMETER", f"Unknown query parameter(s): {', '.join(extra)}")

    def check_id(doc_id: str) -> None:
        if not _ID_RE.match(doc_id):
            raise ApiError(400, "INVALID_ID", "Malformed id")

    def canonical_redirect(request: Request, *, projects: bool) -> RedirectResponse | None:
        raw = dict(request.query_params)
        wanted = canonical_query(raw, settings, projects=projects)
        if request.url.query != wanted:
            target = request.url.path + (f"?{wanted}" if wanted else "")
            return RedirectResponse(target, status_code=308, headers={"Cache-Control": settings.cache_control})
        return None

    # ------------------------------------------------------------------ errors
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        headers = {"Cache-Control": ERROR_CACHE if exc.status in (400, 404) else "no-store"}
        if exc.retry_after:
            headers["Retry-After"] = str(exc.retry_after)
        return JSONResponse(errors.err(exc.code, exc.message), status_code=exc.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(errors.err("INVALID_PARAMETER", "Invalid request"), status_code=400,
                            headers={"Cache-Control": ERROR_CACHE})

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "NOT_FOUND" if exc.status_code == 404 else "METHOD_NOT_ALLOWED" if exc.status_code == 405 else "HTTP_ERROR"
        return JSONResponse(errors.err(code, "Not found" if exc.status_code == 404 else str(exc.detail)),
                            status_code=exc.status_code, headers={"Cache-Control": ERROR_CACHE})

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error")
        return JSONResponse(errors.err("INTERNAL_ERROR", "Internal error"), status_code=500,
                            headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------ health
    @app.get("/v1/health")
    async def health(deep: bool = False) -> JSONResponse:
        data: dict[str, Any] = {"status": "ok"}
        if deep:
            await catalog().gw.ping()
            gw = catalog().gw
            data.update(queries=gw.queries, peakInFlight=gw.peak_in_flight, rejectedBusy=gw.rejected_busy)
        return JSONResponse(errors.ok(data), headers={"Cache-Control": "no-store"})

    # ------------------------------------------------------------------ properties
    # NOTE: literal sub-paths (facets) are declared before the {id} route.
    @app.get("/v1/properties/{category}/facets")
    async def property_facets(category: str, request: Request, city: str | None = None) -> JSONResponse:
        check_category(category)
        only_params(request, "city")
        q = parse_property_query({"city": city} if city else {}, settings)
        data = await catalog().facets(category, q.city)
        return cached(errors.ok(data), ["homz-api", f"properties:{category}", "aggregates"])

    def export_paging(request: Request) -> tuple[int, int]:
        only_params(request, "page", "limit")
        try:
            page = int(request.query_params.get("page", "1"))
            limit = int(request.query_params.get("limit", str(settings.export_max_page_size)))
        except ValueError:
            raise ApiError(400, "INVALID_PARAMETER", "page and limit must be integers") from None
        if page < 1 or not 1 <= limit <= settings.export_max_page_size or (page - 1) * limit > settings.max_skip:
            raise ApiError(400, "INVALID_PARAMETER", f"page >= 1 and 1 <= limit <= {settings.export_max_page_size}")
        return page, limit

    @app.get("/v1/properties/{category}/export")
    async def property_export(category: str, request: Request) -> JSONResponse:
        check_category(category)
        page, limit = export_paging(request)
        rows, total = await catalog().export_properties(category, page, limit)
        return cached(errors.page(rows, page=page, limit=limit, total=total), ["homz-api", f"properties:{category}", "export"])

    @app.get("/v1/projects/{kind}/export")
    async def project_export(kind: str, request: Request) -> JSONResponse:
        check_kind(kind)
        page, limit = export_paging(request)
        rows, total = await catalog().export_projects(kind, page, limit)
        return cached(errors.page(rows, page=page, limit=limit, total=total), ["homz-api", f"projects:{kind}", "export"])

    # ------------------------------------------------------------------ site plan (precomputed `site` fields)
    def site_paging(request: Request, default: int, maximum: int) -> tuple[int, int]:
        try:
            page = int(request.query_params.get("page", "1"))
            limit = int(request.query_params.get("limit", str(default)))
        except ValueError:
            raise ApiError(400, "INVALID_PARAMETER", "page and limit must be integers") from None
        if page < 1 or not 1 <= limit <= maximum or (page - 1) * limit > settings.max_skip:
            raise ApiError(400, "INVALID_PARAMETER", f"page >= 1 and 1 <= limit <= {maximum}")
        return page, limit

    @app.get("/v1/properties/{category}/site-page")
    async def property_site_page(category: str, request: Request) -> JSONResponse:
        check_category(category)
        only_params(request, "page", "limit")
        page, limit = site_paging(request, 24, 100)
        rows, total = await site().site_page(category, page, limit)
        return cached(errors.page(rows, page=page, limit=limit, total=total), ["homz-api", f"properties:{category}", "site"])

    @app.get("/v1/properties/{category}/site-filter")
    async def property_site_filter(category: str, request: Request) -> Response:
        """The site's filtered listing view (what /api/listings and the filtered hubs show): the same filters, the same
        sorted order, one page. Query keys are allow-listed; the canonical form (lower-case q, defaults dropped, keys
        sorted) is enforced with a 308 so the CDN keeps one entry per distinct query."""
        check_category(category)
        only_params(request, *FK.FILTER_PARAMS, "page", "limit")
        raw = dict(request.query_params)
        params = FK.normalise(raw)
        problem = FK.valid(params)
        if problem:
            raise ApiError(400, "INVALID_PARAMETER", problem)
        page, limit = site_paging(request, 24, 100)
        canon = {**params, **({"page": str(page)} if page > 1 else {}), **({"limit": str(limit)} if limit != 24 else {})}
        wanted = "&".join(f"{k}={quote(v, safe='')}" for k, v in sorted(canon.items()))
        have = "&".join(f"{k}={quote(v, safe='')}" for k, v in sorted(raw.items()))
        if wanted != have:
            return RedirectResponse(f"{request.url.path}?{wanted}" if wanted else request.url.path, status_code=308,
                                    headers={"Cache-Control": "public, s-maxage=86400"})
        rows, total = await site().filtered(category, params, page, limit)
        return cached(errors.page(rows, page=page, limit=limit, total=total), ["homz-api", f"properties:{category}", "site"])

    @app.get("/v1/properties/{category}/slice")
    async def property_slice(category: str, request: Request) -> JSONResponse:
        check_category(category)
        only_params(request, "sector", "society", "society_slug", "corridor", "locality", "order", "page", "limit")
        sector = request.query_params.get("sector") or None
        society = request.query_params.get("society") or None
        society_slug = request.query_params.get("society_slug") or None
        corridor = request.query_params.get("corridor") or None
        locality = request.query_params.get("locality") or None
        order = request.query_params.get("order", "pos")
        if order not in ("pos", "spos") or (corridor and not KEY_RE.match(corridor)) or (locality and not KEY_RE.match(locality)) or (sector and not KEY_RE.match(sector)) or (society and not KEY_RE.match(society)) or (society_slug and not KEY_RE.match(society_slug)):
            raise ApiError(400, "INVALID_PARAMETER", "bad sector, society or order")
        page, limit = site_paging(request, 200, settings.export_max_page_size)
        rows, total = await site().slice(category, sector=sector, society=society, page=page, limit=limit,
                                               order=order, society_slug=society_slug, corridor=corridor, locality=locality)
        return cached(errors.page(rows, page=page, limit=limit, total=total), ["homz-api", f"properties:{category}", "site"])

    @app.get("/v1/properties/{category}/by-ids")
    async def property_by_ids(category: str, request: Request) -> JSONResponse:
        check_category(category)
        only_params(request, "ids")
        ids = [i for i in request.query_params.get("ids", "").split(",") if i]
        if not ids or len(ids) > MAX_IDS or not all(_ID_RE.match(i) for i in ids):
            raise ApiError(400, "INVALID_PARAMETER", f"ids: 1..{MAX_IDS} comma-separated ids")
        return cached(errors.ok(await site().by_ids(category, ids)), ["homz-api", f"properties:{category}", "site"])

    @app.get("/v1/properties/{category}/by-slug/{slug}")
    async def property_by_slug(category: str, slug: str) -> JSONResponse:
        check_category(category)
        entry = await site().by_slug(category, slug)
        return cached(errors.ok(entry), ["homz-api", f"properties:{category}", f"property:{entry['row']['id']}", "site"])

    @app.get("/v1/properties/{category}/by-tail/{tail}")
    async def property_by_tail(category: str, tail: str) -> JSONResponse:
        check_category(category)
        return cached(errors.ok(await site().by_tail(category, tail)), ["homz-api", f"properties:{category}", "site"])

    @app.get("/v1/site/status")
    async def site_status() -> JSONResponse:
        """Operator check before flipping the site to api mode: is the derived data complete? Never cached."""
        return JSONResponse(errors.ok(await site().readiness()), headers={"Cache-Control": "no-store"})

    @app.get("/v1/site/projects/{city}/by-slug/{slug}")
    async def site_project_by_slug(city: str, slug: str) -> JSONResponse:
        data = await site().project_by_slug(city, slug)
        return cached(errors.ok(data), ["homz-api", "projects:site", f"project:{data['canonicalSlug']}", "site"])

    @app.get("/v1/site/projects/{city}/match/{wanted}")
    async def site_project_match(city: str, wanted: str) -> JSONResponse:
        return cached(errors.ok(await site().project_match(city, wanted)), ["homz-api", "projects:site", "site"])

    @app.get("/v1/site/projects/{city}")
    async def site_projects(city: str, request: Request) -> JSONResponse:
        only_params(request, "sector", "page", "limit")
        page, limit = site_paging(request, 200, 200)
        sector = request.query_params.get("sector") or None
        rows, total = await site().projects_page(city, page, limit, sector)
        return cached(errors.page(rows, page=page, limit=limit, total=total), ["homz-api", "projects:site", "site"])

    @app.get("/v1/site/aggregates/{agg_id}")
    async def site_aggregate(agg_id: str) -> JSONResponse:
        return cached(errors.ok(await site().aggregate(agg_id)), ["homz-api", "aggregates", "site"])

    @app.get("/v1/sitemap/{kind}/units")
    async def sitemap_units(kind: str, request: Request, page: int = 1) -> JSONResponse:
        only_params(request, "page")
        check_category(kind)
        if page < 1 or page > 1000:
            raise ApiError(400, "INVALID_PARAMETER", "page out of range")
        items, total = await site().sitemap_units(kind, page)
        return cached(errors.page(items, page=page, limit=settings.sitemap_page_size, total=total),
                      ["homz-api", f"properties:{kind}", "sitemap", "site"])

    @app.get("/v1/properties/{category}/{doc_id}")
    async def property_detail(category: str, doc_id: str) -> JSONResponse:
        check_category(category)
        check_id(doc_id)
        row = await catalog().property_detail(category, doc_id)
        return cached(errors.ok(row), ["homz-api", f"properties:{category}", f"property:{doc_id}"])

    @app.get("/v1/properties/{category}")
    async def property_list(category: str, request: Request) -> Response:
        check_category(category)
        if (redirect := canonical_redirect(request, projects=False)) is not None:
            return redirect
        q = parse_property_query(dict(request.query_params), settings)
        cards, total, source = await catalog().list_properties(category, q)
        return cached(
            errors.page(cards, page=q.page, limit=q.limit, total=total),
            ["homz-api", f"properties:{category}"],
            extra={"X-Homz-Rank-Source": source},
        )

    # ------------------------------------------------------------------ projects
    @app.get("/v1/projects/{kind}/{doc_id}")
    async def project_detail(kind: str, doc_id: str) -> JSONResponse:
        check_kind(kind)
        check_id(doc_id)
        row = await catalog().project_detail(kind, doc_id)
        return cached(errors.ok(row), ["homz-api", f"projects:{kind}", f"project:{doc_id}"])

    @app.get("/v1/projects/{kind}")
    async def project_list(kind: str, request: Request) -> Response:
        check_kind(kind)
        if (redirect := canonical_redirect(request, projects=True)) is not None:
            return redirect
        q = parse_project_query(dict(request.query_params), settings)
        cards, total, source = await catalog().list_projects(kind, q)
        return cached(
            errors.page(cards, page=q.page, limit=q.limit, total=total),
            ["homz-api", f"projects:{kind}"],
            extra={"X-Homz-Rank-Source": source},
        )

    # ------------------------------------------------------------------ aggregates
    @app.get("/v1/stats/sectors")
    async def sector_stats(request: Request, category: str = "sale", city: str | None = None) -> JSONResponse:
        only_params(request, "category", "city")
        check_category(category)
        q = parse_property_query({"city": city} if city else {}, settings)
        data = await catalog().sector_stats(category, q.city)
        return cached(errors.ok(data), ["homz-api", f"properties:{category}", "aggregates"])

    @app.get("/v1/freshness")
    async def freshness(request: Request) -> JSONResponse:
        only_params(request)
        return cached(errors.ok(await catalog().freshness()), ["homz-api", "aggregates"])

    @app.get("/v1/sitemap/{kind}")
    async def sitemap(kind: str, request: Request, page: int = 1) -> JSONResponse:
        only_params(request, "page")
        if kind not in SITEMAP_KINDS:
            raise ApiError(404, "NOT_FOUND", "Unknown sitemap category")
        if page < 1 or page > 1000:
            raise ApiError(400, "INVALID_PARAMETER", "page out of range")
        items, total = await catalog().sitemap(kind, page)
        size = settings.sitemap_page_size
        tag = f"projects:{kind.split('-', 1)[1]}" if kind.startswith("project-") else f"properties:{kind}"
        payload = errors.page(items, page=page, limit=size, total=total)
        return cached(payload, ["homz-api", tag, "sitemap"])

    return app


try:  # the module-level `app` is what Vercel / uvicorn import
    app = create_app()
except Exception:  # pragma: no cover - import must never fail on config
    logging.getLogger("homz.api").exception("failed to create app")
    raise
