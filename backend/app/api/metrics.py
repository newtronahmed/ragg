"""Prometheus metrics endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from app.observability.metrics import MetricsRegistry

router = APIRouter()


@router.get("/metrics")
async def metrics(request: Request) -> PlainTextResponse:
    registry: MetricsRegistry = request.app.state.metrics
    return PlainTextResponse(
        registry.render_prometheus(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
