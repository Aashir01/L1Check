"""The application: middleware, error pages and wiring."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import __version__
from ..config import Settings, get_settings
from ..db import Database
from ..extraction import Extractor
from ..services import NotFound, UserError
from ..storage import Storage, open_storage
from ..worker import Worker

log = logging.getLogger("l1check.web")


@dataclass
class Services:
    settings: Settings
    db: Database
    storage: Storage
    extractor: Extractor
    worker: Worker


class LoginRequired(Exception):
    pass


class BodyLimit:
    """Stops reading a request once it is larger than allowed, with or without a Content-Length header."""

    def __init__(self, app: ASGIApp, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = dict(scope["headers"]).get(b"content-length", b"0")
        if length.isdigit() and int(length) > self.limit:
            await self._refuse(scope, send)
            return
        seen = 0

        async def counted() -> Message:
            nonlocal seen
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > self.limit:
                    raise HTTPException(413, "The upload is too large.")
            return msg

        await self.app(scope, counted, send)

    async def _refuse(self, scope: Scope, send: Send) -> None:
        async def nothing() -> Message:
            return {"type": "http.disconnect"}

        await JSONResponse({"detail": "The upload is too large."}, 413)(scope, nothing, send)


CSP = (
    "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
    "frame-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def create_app(settings: Settings | None = None, extractor: Extractor | None = None) -> FastAPI:
    settings = settings or get_settings()
    db = Database(settings.database_url)
    storage = open_storage(settings)
    extractor = extractor or Extractor(settings)
    worker = Worker(settings, db, storage, extractor)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        db.migrate()
        if settings.worker == "inline":
            worker.start()
        log.info("started version=%s model_reading=%s worker=%s", __version__, extractor.uses_model, settings.worker)
        yield
        if settings.worker == "inline":
            worker.stop()
        db.engine.dispose()

    app = FastAPI(
        title="L1Check API",
        version=__version__,
        description="Examine documents against a letter of credit and UCP 600. Authenticate with `Authorization: Bearer <API key>`.",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.services = Services(settings, db, storage, extractor, worker)

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        rid = uuid.uuid4().hex[:12]
        started = time.perf_counter()
        # A form on another site must not be able to act here, not even on the login page.
        if request.method not in ("GET", "HEAD", "OPTIONS") and not request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            foreign = request.headers.get("sec-fetch-site") in ("cross-site", "same-site")
            if origin and origin != "null":
                hosts = {request.headers.get("host", ""), urlsplit(settings.base_url).netloc}
                foreign = foreign or urlsplit(origin).netloc not in hosts
            if foreign:
                return Response("This request came from another site and was refused.", 403, media_type="text/plain")
        try:
            response = await call_next(request)
        except Exception:
            log.exception("request failed id=%s path=%s", rid, request.url.path)
            response = _error(request, 500, "Something went wrong on our side. It has been logged.", rid)
        h = response.headers
        h.setdefault("Content-Security-Policy", CSP)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        h["X-Request-ID"] = rid
        if settings.secure_cookies:
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        if not request.url.path.startswith("/static/"):
            h.setdefault("Cache-Control", "no-store")
            if request.url.path not in ("/healthz", "/readyz"):
                ms = (time.perf_counter() - started) * 1000
                log.info("%s %s %s %.0fms id=%s", request.method, request.url.path, response.status_code, ms, rid)
        return response

    from .api import router as api_router
    from .pages import router as pages_router
    from .pages import templates
    from .tools import router as tools_router

    def _error(request: Request, code: int, message: str, rid: str = "") -> Response:
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": message}, code)
        titles = {403: "Not allowed", 404: "Not found", 413: "Too large", 500: "Something went wrong"}
        return templates.TemplateResponse(
            request,
            "error.html",
            {"title": titles.get(code, "That did not work"), "message": message, "rid": rid, "user": None},
            status_code=code,
        )

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, _: LoginRequired) -> Response:
        target = request.url.path if request.method == "GET" else "/"
        return RedirectResponse(f"/login?next={quote(target)}" if target != "/" else "/login", 303)

    @app.exception_handler(NotFound)
    async def _missing(request: Request, _: NotFound) -> Response:
        return _error(request, 404, "This page or record does not exist, or belongs to another workspace.")

    @app.exception_handler(UserError)
    async def _user_error(request: Request, exc: UserError) -> Response:
        return _error(request, 400, str(exc))

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> Response:
        messages = {404: "This page does not exist.", 405: "That action is not available here."}
        detail = exc.detail if isinstance(exc.detail, str) else "The request could not be handled."
        r = _error(request, exc.status_code, messages.get(exc.status_code, detail))
        for k, v in (exc.headers or {}).items():
            r.headers[k] = v
        return r

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith("/api/"):
            errors = [{"field": ".".join(str(x) for x in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
            return JSONResponse({"detail": "The request is not valid.", "errors": errors}, 422)
        fields = ", ".join(sorted({str(e["loc"][-1]).replace("_", " ") for e in exc.errors()}))
        return _error(request, 422, f"Check these fields and try again: {fields}.")

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> Response:
        try:
            with db.engine.connect() as conn:
                conn.execute(text("SELECT 1 FROM workspaces LIMIT 1"))
            settings.data_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            log.exception("not ready")
            return JSONResponse({"status": "not ready"}, 503)
        return JSONResponse({"status": "ready"})

    app.include_router(api_router)
    app.include_router(pages_router)
    app.include_router(tools_router)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    # Room for several files in one form.
    app.add_middleware(BodyLimit, limit=settings.max_upload_mb * 1024 * 1024 * 5)
    return app
