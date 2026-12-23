"""HTTP observability middleware and Prometheus /metrics endpoint."""
from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import Response


def install_observability(app: FastAPI, service: Any, processing_store: Any) -> None:
    @app.middleware("http")
    async def observe_requests(request: Request, call_next):
        from ..observability import record_http, start_span

        started = time.perf_counter()
        traceparent = request.headers.get("traceparent")
        status_code = 500
        with start_span("http.request", {"http.method": request.method, "http.route": request.url.path}, traceparent) as trace_id:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Trace-Id"] = trace_id
        record_http(request.method, request.url.path, status_code, time.perf_counter() - started)
        return response

    @app.get("/metrics")
    async def prometheus_metrics():
        from ..observability import METRICS, collect_runtime_gauges

        extra = await asyncio.to_thread(collect_runtime_gauges, service, processing_store)
        body = METRICS.render_prometheus(extra)
        return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")
