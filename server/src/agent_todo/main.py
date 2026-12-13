"""Application factory."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, migrate, web
from .agent_help import render_guide
from .api import base_url
from .api import router as api_router
from .config import Settings, get_settings
from .db import make_pool
from .errors import AppError
from .events import EventHub
from .service import TodoService

log = logging.getLogger("agent_todo")
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    database_url = settings.require_db()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.auto_migrate:
            for attempt in range(15):
                try:
                    await asyncio.to_thread(migrate.migrate, database_url)
                    break
                except psycopg.OperationalError as exc:
                    if attempt == 14:
                        raise
                    log.warning("database not reachable (%s); retrying", exc)
                    await asyncio.sleep(2)
        pool = make_pool(database_url, settings.db_pool_min, settings.db_pool_max)
        await pool.open(wait=True, timeout=30)
        app.state.pool = pool
        app.state.svc = TodoService(pool, settings.max_tasks_per_list)
        app.state.hub = EventHub(database_url, app.state.svc)
        app.state.hub.start()
        try:
            await asyncio.wait_for(app.state.hub.ready.wait(), 30)
            yield
        finally:
            await app.state.hub.close()
            await pool.close()

    app = FastAPI(
        title="Agent Todo",
        version=__version__,
        summary="Shared todo lists for agents and operators. No credentials. Read /llms.txt first.",
        lifespan=lifespan,
    )
    app.state.settings = settings

    # ---- middleware (last added runs first)

    @app.middleware("http")
    async def guard_writes(request: Request, call_next):
        if request.method in UNSAFE:
            if settings.read_only:
                return _err(AppError(503, "read_only", "The server is in read-only mode"))
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > settings.max_body_bytes:
                return _err(AppError(413, "too_large", f"Request body over {settings.max_body_bytes} bytes"))
            # Cross-site request guard: a browser page on another origin may not write.
            origin = request.headers.get("origin")
            if (
                origin
                and origin != "null"
                and origin not in settings.cors_origins_list
                and urlsplit(origin).netloc != request.headers.get("host", "")
            ):
                return _err(AppError(403, "cross_origin", "Cross-origin writes are not allowed",
                                     hint="Add the origin to AGENT_TODO_CORS_ORIGINS to allow it."))
        return await call_next(request)

    if settings.cors_origins_list:
        app.add_middleware(
            CORSMiddleware, allow_origins=settings.cors_origins_list, allow_methods=["*"],
            allow_headers=["*"], expose_headers=["ETag", "Location"], allow_credentials=False,
        )
    if settings.allowed_hosts_list != ["*"]:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts_list)

    # ---- errors

    @app.exception_handler(AppError)
    async def app_error(_: Request, exc: AppError):
        return _err(exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        details = [
            {"loc": [str(p) for p in e.get("loc", [])], "msg": e.get("msg", "")} for e in exc.errors()
        ]
        summary = "; ".join(f"{'.'.join(d['loc'])}: {d['msg']}" for d in details[:5])
        return _err(AppError(422, "validation_error", f"Invalid request: {summary}",
                             hint="Fix the fields named above. See /llms.txt for request examples.",
                             details=details))

    # ---- system routes

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request):
        try:
            async with request.app.state.pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT count(*) AS n FROM schema_migrations WHERE version <= %s", (migrate.LATEST_VERSION,)
                )
                applied = (await cur.fetchone())["n"]
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"status": "unavailable", "error": str(exc)}, status_code=503)
        if applied < len(migrate.available_migrations()):
            return JSONResponse({"status": "migrations_pending"}, status_code=503)
        return {"status": "ready"}

    @app.get("/llms.txt", include_in_schema=False)
    @app.get("/help", include_in_schema=False)
    async def llms_txt(request: Request):
        return PlainTextResponse(render_guide(base_url(request)))

    app.include_router(api_router)
    app.mount("/static", StaticFiles(packages=[("agent_todo", "static")]), name="static")
    app.include_router(web.router)  # last: its /{slug} route catches the rest
    return app


def _err(exc: AppError) -> JSONResponse:
    return JSONResponse(exc.body(), status_code=exc.status)
