"""FastAPI application factory, request logging middleware, and router wiring."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response

from app.api.health import router as health_router
from app.api.me import router as me_router
from app.api.metrics import router as metrics_router
from app.core.config import Settings
from app.core.db import create_engine, create_sessionmaker
from app.observability.logging import SafeJsonFormatter
from app.observability.metrics import ALLOWED_LABEL_VALUES, MetricsRegistry

logger = logging.getLogger("app.api")
ALLOWED_ENDPOINTS = ALLOWED_LABEL_VALUES["endpoint"]
ALLOWED_METHODS = ALLOWED_LABEL_VALUES["method"]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await app.state.engine.dispose()


def _normalize_endpoint(request: Request) -> str:
    route = request.scope.get("route")
    template = getattr(route, "path", None)
    path = template if isinstance(template, str) else request.url.path
    return path if path in ALLOWED_ENDPOINTS else "/unknown"


async def request_logging_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    request_id = uuid.uuid4().hex
    request.state.request_id = request_id
    started = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        endpoint = _normalize_endpoint(request)
        method = request.method if request.method in ALLOWED_METHODS else "GET"
        status_class = f"{status_code // 100}xx"
        labels = {"endpoint": endpoint, "method": method}
        metrics: MetricsRegistry = request.app.state.metrics
        try:
            metrics.increment("http_requests_total", {**labels, "status_class": status_class})
            metrics.observe("http_request_duration_ms", elapsed_ms, labels)
        except ValueError:
            logger.warning("metric recording rejected by bounded-label guard")
        tenant_id = getattr(request.state, "tenant_id", None)
        logger.info(
            "request completed",
            extra={
                "request_id": request_id,
                "tenant_id": tenant_id,
                "method": request.method,
                "endpoint": endpoint,
                "status_class": status_class,
                "latency_ms": round(elapsed_ms, 2),
            },
        )


def _configure_app_logging() -> None:
    logger.setLevel(logging.INFO)
    if not any(isinstance(handler.formatter, SafeJsonFormatter) for handler in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(SafeJsonFormatter())
        logger.addHandler(handler)


def create_app(settings: Settings | None = None) -> FastAPI:
    effective_settings = settings if settings is not None else Settings()  # type: ignore[call-arg]
    _configure_app_logging()
    engine = create_engine(effective_settings)
    app = FastAPI(title="Hybrid RAG Engine", lifespan=lifespan)
    app.state.settings = effective_settings
    app.state.engine = engine
    app.state.sessionmaker = create_sessionmaker(engine)
    app.state.metrics = MetricsRegistry()
    app.middleware("http")(request_logging_middleware)
    app.include_router(me_router)
    app.include_router(health_router)
    app.include_router(metrics_router)
    return app


def __getattr__(name: str) -> Any:
    # Lazy module-level app so importing create_app in tests does not require env.
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    raise AttributeError(name)
