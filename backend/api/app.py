from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.responses import Response

from backend.api.account_routes import router as account_router
from backend.api.ai_routes import router as ai_router
from backend.api.ai_session_routes import router as ai_session_router
from backend.api.job_routes import router as job_router
from backend.api.routes import router
from backend.infrastructure.database import SessionLocal, create_schema
from backend.services.seed import seed_development_data
from backend.shared.config import get_settings
from backend.shared.errors import DomainError
from backend.shared.ids import new_id

logger = logging.getLogger("scheduler")
REQUEST_COUNT = Counter(
    "scheduler_http_requests_total", "HTTP request count", ["method", "path", "status"]
)
REQUEST_LATENCY = Histogram(
    "scheduler_http_request_seconds", "HTTP request duration", ["method", "path"]
)


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if settings.app_env.lower() == "test":
            create_schema()
        else:
            expected_revision = ScriptDirectory.from_config(
                Config("alembic.ini")
            ).get_current_head()
            try:
                with SessionLocal() as db:
                    revision = db.scalar(text("SELECT version_num FROM alembic_version"))
            except SQLAlchemyError:
                revision = None
            if revision != expected_revision:
                raise RuntimeError("database migrations are not current; run alembic upgrade head")
        if settings.is_production:
            with SessionLocal() as db:
                if db.bind is None or db.bind.dialect.name != "postgresql":
                    raise RuntimeError("production requires PostgreSQL")
                if db.scalar(
                    text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user")
                ):
                    raise RuntimeError("production runtime database role must not bypass RLS")
        with SessionLocal() as db:
            seed_development_data(db)
        from backend.services.local_worker import LocalWorker

        worker = LocalWorker()
        worker.start()
        try:
            yield
        finally:
            worker.stop()

    app = FastAPI(
        title="中国普通高中排课系统 API",
        version="0.1.0",
        docs_url=None if settings.is_production else "/api/docs",
        openapi_url=None if settings.is_production else "/api/openapi.json",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.web_origin],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def trace_requests(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.trace_id = request.headers.get("X-Trace-Id") or new_id()
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "request_failed",
                extra={
                    "trace_id": request.state.trace_id,
                    "method": request.method,
                    "path": request.url.path,
                },
            )
            raise
        duration = time.perf_counter() - started
        route = request.scope.get("route")
        path = getattr(route, "path", request.url.path)
        REQUEST_COUNT.labels(request.method, path, response.status_code).inc()
        REQUEST_LATENCY.labels(request.method, path).observe(duration)
        response.headers["X-Trace-Id"] = request.state.trace_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(DomainError)
    async def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            media_type="application/problem+json",
            content={
                "type": f"https://scheduler.local/problems/{exc.code}",
                "title": exc.title,
                "status": exc.status,
                "detail": exc.detail or exc.title,
                "code": exc.code,
                "trace_id": str(request.state.trace_id),
                "field_errors": exc.field_errors,
                "related_entities": exc.related_entities,
                "remediation_links": exc.remediation_links,
            },
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        field_errors: dict[str, list[str]] = {}
        for error in exc.errors():
            path = ".".join(str(part) for part in error["loc"] if part != "body")
            field_errors.setdefault(path or "request", []).append(error["msg"])
        return JSONResponse(
            status_code=422,
            media_type="application/problem+json",
            content={
                "type": "https://scheduler.local/problems/request.validation",
                "title": "请求数据校验失败",
                "status": 422,
                "detail": "请检查填写内容。",
                "code": "request.validation",
                "trace_id": str(request.state.trace_id),
                "field_errors": field_errors,
                "related_entities": [],
                "remediation_links": [],
            },
        )

    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(request: Request, _: IntegrityError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            media_type="application/problem+json",
            content={
                "type": "https://scheduler.local/problems/data.conflict",
                "title": "数据冲突",
                "status": 409,
                "detail": "相同数据已存在，或关联数据已发生变化。",
                "code": "data.conflict",
                "trace_id": str(request.state.trace_id),
                "field_errors": {},
                "related_entities": [],
                "remediation_links": [],
            },
        )

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/ready")
    def ready() -> JSONResponse:
        from backend.services.readiness import check_dependencies

        checks = check_dependencies()
        ok = all(checks.values())
        return JSONResponse(
            status_code=200 if ok else 503,
            content={"status": "ready" if ok else "unavailable", "checks": checks},
        )

    @app.get("/api/metrics", include_in_schema=False)
    def metrics() -> Response:
        from backend.services.recovery_metrics import recovery_metrics

        return Response(generate_latest() + recovery_metrics(), media_type=CONTENT_TYPE_LATEST)

    app.include_router(account_router)
    app.include_router(router)
    app.include_router(job_router)
    app.include_router(ai_router)
    app.include_router(ai_session_router)

    return app


app = create_app()
