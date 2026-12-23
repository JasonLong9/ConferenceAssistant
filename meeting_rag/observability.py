"""Lightweight Prometheus metrics and OpenTelemetry request tracing.

No third-party metrics library is required so CI and the runtime delivery ZIP
remain dependency-free. When ``opentelemetry`` is installed, W3C trace context
and request spans are emitted automatically; OTLP export activates only when
``OTEL_EXPORTER_OTLP_ENDPOINT`` is explicitly configured.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import uuid
from collections import defaultdict
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, Optional, Tuple

DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0)
SLOW_QUERY_SECONDS = 0.2

_DYNAMIC_SEGMENT_RE = re.compile(
    r"/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,}|\d+)(?=/|$)"
)


def normalize_route(path: str) -> str:
    """Collapse UUIDs/IDs so Prometheus label cardinality stays bounded."""
    if not path:
        return "/"
    return _DYNAMIC_SEGMENT_RE.sub("/:id", path)


def _escape_label(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt_labels(labels: Tuple[Tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{_escape_label(v)}"' for k, v in labels) + "}"


class MetricsRegistry:
    """Thread-safe Prometheus text-exposition collector."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], float] = defaultdict(float)
        self._gauges: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], float] = {}
        self._hist_buckets: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], list[int]] = {}
        self._hist_sum: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], float] = defaultdict(float)
        self._hist_count: Dict[Tuple[str, Tuple[Tuple[str, str], ...]], int] = defaultdict(int)
        self._meta: Dict[str, Tuple[str, str]] = {}
        self._gpu_cache: Tuple[float, Optional[Tuple[float, float, float]]] = (0.0, None)

    def _register(self, name: str, metric_type: str, help_text: str) -> None:
        if name not in self._meta:
            self._meta[name] = (metric_type, help_text)

    def inc(self, name: str, value: float = 1.0, help_text: str = "", **labels: Any) -> None:
        key = (name, tuple(sorted((k, str(v)) for k, v in labels.items())))
        with self._lock:
            self._register(name, "counter", help_text or name)
            self._counters[key] += float(value)

    def set_gauge(self, name: str, value: float, help_text: str = "", **labels: Any) -> None:
        key = (name, tuple(sorted((k, str(v)) for k, v in labels.items())))
        with self._lock:
            self._register(name, "gauge", help_text or name)
            self._gauges[key] = float(value)

    def observe(self, name: str, value: float, help_text: str = "", **labels: Any) -> None:
        key = (name, tuple(sorted((k, str(v)) for k, v in labels.items())))
        with self._lock:
            self._register(name, "histogram", help_text or name)
            buckets = self._hist_buckets.get(key)
            if buckets is None:
                buckets = [0] * (len(DURATION_BUCKETS) + 1)
                self._hist_buckets[key] = buckets
            for idx, bound in enumerate(DURATION_BUCKETS):
                if value <= bound:
                    buckets[idx] += 1
            buckets[-1] += 1  # +Inf
            self._hist_sum[key] += float(value)
            self._hist_count[key] += 1

    def snapshot_counts(self) -> Dict[str, float]:
        """Return flat summary counters for tests and JSON diagnostics."""
        with self._lock:
            out: Dict[str, float] = {}
            for (name, labels), val in self._counters.items():
                out[name + _fmt_labels(labels)] = val
            return out

    def sample_gpu(self, *, ttl_seconds: float = 5.0) -> Optional[Tuple[float, float, float]]:
        now = time.monotonic()
        ts, cached = self._gpu_cache
        if now - ts < ttl_seconds:
            return cached
        sample: Optional[Tuple[float, float, float]] = None
        try:
            proc = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2.0,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
                if len(parts) == 3:
                    sample = (float(parts[0]), float(parts[1]), float(parts[2]))
        except Exception:
            sample = None
        self._gpu_cache = (now, sample)
        return sample

    def render_prometheus(self, extra_gauges: Optional[Iterable[Tuple[str, str, float, Dict[str, Any]]]] = None) -> str:
        lines = []
        with self._lock:
            meta = dict(self._meta)
            counters = dict(self._counters)
            gauges = dict(self._gauges)
            hist_buckets = {k: list(v) for k, v in self._hist_buckets.items()}
            hist_sum = dict(self._hist_sum)
            hist_count = dict(self._hist_count)

        if extra_gauges:
            for name, help_text, value, labels in extra_gauges:
                meta.setdefault(name, ("gauge", help_text))
                key = (name, tuple(sorted((k, str(v)) for k, v in labels.items())))
                gauges[key] = float(value)

        by_name_c: Dict[str, list] = defaultdict(list)
        for (name, labels), val in sorted(counters.items()):
            by_name_c[name].append((labels, val))
        by_name_g: Dict[str, list] = defaultdict(list)
        for (name, labels), val in sorted(gauges.items()):
            by_name_g[name].append((labels, val))
        by_name_h: Dict[str, list] = defaultdict(list)
        for (name, labels), buckets in sorted(hist_buckets.items()):
            by_name_h[name].append((labels, buckets, hist_sum[(name, labels)], hist_count[(name, labels)]))

        for name in sorted(meta):
            mtype, help_text = meta[name]
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {mtype}")
            if mtype == "counter":
                for labels, val in by_name_c.get(name, []):
                    lines.append(f"{name}{_fmt_labels(labels)} {val}")
            elif mtype == "gauge":
                for labels, val in by_name_g.get(name, []):
                    lines.append(f"{name}{_fmt_labels(labels)} {val}")
            elif mtype == "histogram":
                for labels, buckets, hsum, hcnt in by_name_h.get(name, []):
                    for idx, bound in enumerate(DURATION_BUCKETS):
                        bl = _fmt_labels(tuple(sorted((*labels, ("le", str(bound))))))
                        lines.append(f"{name}_bucket{bl} {buckets[idx]}")
                    inf_l = _fmt_labels(tuple(sorted((*labels, ("le", "+Inf")))))
                    lines.append(f"{name}_bucket{inf_l} {buckets[-1]}")
                    ls = _fmt_labels(labels)
                    lines.append(f"{name}_sum{ls} {hsum:.6f}")
                    lines.append(f"{name}_count{ls} {hcnt}")
        return "\n".join(lines) + "\n"


METRICS = MetricsRegistry()


def record_http(method: str, path: str, status: int, duration_seconds: float) -> None:
    route = normalize_route(path)
    METRICS.inc("ca_http_requests_total", help_text="Total HTTP requests.", method=method, route=route, status=status)
    METRICS.observe("ca_http_request_duration_seconds", duration_seconds,
                    help_text="HTTP request latency in seconds.", method=method, route=route)


def record_rag_search(mode: str, duration_seconds: float, *, reranked: bool = False, rerank_seconds: float = 0.0) -> None:
    METRICS.inc("ca_rag_search_total", help_text="Total RAG search calls.", mode=mode)
    METRICS.observe("ca_rag_search_duration_seconds", duration_seconds,
                    help_text="RAG search latency in seconds.", mode=mode)
    if reranked:
        METRICS.inc("ca_rag_rerank_total", help_text="Total RAG rerank executions.")
        METRICS.observe("ca_rag_rerank_duration_seconds", rerank_seconds,
                        help_text="RAG ONNX reranker latency in seconds.")


def record_redis_cache(result: str) -> None:
    METRICS.inc("ca_redis_cache_requests_total", help_text="Redis vector cache lookups by outcome.", result=result)
    if result in ("error", "circuit_open"):
        METRICS.inc("ca_redis_degrade_total", help_text="Times Redis cache degraded to direct vector search.")


def record_db_query(backend: str, duration_seconds: float) -> None:
    METRICS.inc("ca_db_queries_total", help_text="Total database queries executed.", backend=backend)
    METRICS.observe("ca_db_query_duration_seconds", duration_seconds,
                    help_text="Database query execution latency in seconds.", backend=backend)
    if duration_seconds >= SLOW_QUERY_SECONDS:
        METRICS.inc("ca_db_slow_queries_total", help_text="Database queries exceeding 200ms.", backend=backend)


def estimate_llm_cost_cny(prompt_tokens: int, cached_tokens: int, completion_tokens: int) -> float:
    return ((max(0, prompt_tokens - cached_tokens) * 0.30)
            + (max(0, cached_tokens) * 0.015)
            + (max(0, completion_tokens) * 1.20)) / 1_000_000.0


def record_llm_call(model: str, duration_seconds: float, *, ok: bool,
                    prompt_tokens: int = 0, cached_tokens: int = 0, completion_tokens: int = 0) -> None:
    status = "ok" if ok else "error"
    METRICS.inc("ca_llm_requests_total", help_text="Total LLM requests.", model=model, status=status)
    METRICS.observe("ca_llm_duration_seconds", duration_seconds,
                    help_text="LLM request latency in seconds (non-streaming full response time).", model=model)
    if prompt_tokens:
        METRICS.inc("ca_llm_tokens_total", prompt_tokens, help_text="LLM tokens consumed.", model=model, type="prompt")
    if cached_tokens:
        METRICS.inc("ca_llm_tokens_total", cached_tokens, help_text="LLM tokens consumed.", model=model, type="cached")
    if completion_tokens:
        METRICS.inc("ca_llm_tokens_total", completion_tokens, help_text="LLM tokens consumed.", model=model, type="completion")
    cost = estimate_llm_cost_cny(prompt_tokens, cached_tokens, completion_tokens)
    if cost > 0:
        METRICS.inc("ca_llm_estimated_cost_cny_total", cost,
                    help_text="Estimated LLM cost in CNY (reference rate).", model=model)


def collect_runtime_gauges(service: Any = None, processing_store: Any = None) -> list[Tuple[str, str, float, Dict[str, Any]]]:
    """Safely sample MySQL connections, worker queue backlog, and GPU VRAM on scrape."""
    out: list[Tuple[str, str, float, Dict[str, Any]]] = []
    if processing_store is not None and getattr(processing_store, "mysql_dsn", None):
        try:
            with processing_store._connect() as db:
                for row in db.execute("SELECT status, COUNT(*) AS cnt FROM processing_tasks GROUP BY status").fetchall():
                    out.append(("ca_worker_tasks_total", "Processing tasks by status.", float(row["cnt"]), {"status": row["status"]}))
                for row in db.execute("SELECT status, COUNT(*) AS cnt FROM index_jobs GROUP BY status").fetchall():
                    out.append(("ca_worker_index_jobs_total", "Index jobs by status.", float(row["cnt"]), {"status": row["status"]}))
                oldest = db.execute("SELECT MIN(created_at) AS ts FROM processing_tasks WHERE status='queued'").fetchone()
                wait_sec = max(0.0, time.time() - float(oldest["ts"])) if oldest and oldest["ts"] is not None else 0.0
                out.append(("ca_worker_oldest_queued_seconds", "Age of oldest queued task in seconds.", wait_sec, {}))
                retries = db.execute("SELECT COALESCE(SUM(GREATEST(attempts - 1, 0)), 0) AS r FROM processing_tasks").fetchone()
                out.append(("ca_worker_retries_total", "Cumulative task retry attempts.", float(retries["r"] if retries else 0), {}))
                tc = db.execute("SHOW STATUS LIKE 'Threads_connected'").fetchone()
                mc = db.execute("SHOW VARIABLES LIKE 'max_connections'").fetchone()
                if tc:
                    out.append(("ca_db_connections_active", "MySQL active Threads_connected.", float(tc["Value"] if "Value" in tc else tc[1]), {}))
                if mc:
                    out.append(("ca_db_connections_max", "MySQL configured max_connections.", float(mc["Value"] if "Value" in mc else mc[1]), {}))
        except Exception:
            pass
    gpu = METRICS.sample_gpu()
    if gpu is not None:
        used_mib, total_mib, util_pct = gpu
        out.append(("ca_asr_gpu_vram_used_mib", "GPU VRAM used in MiB.", used_mib, {}))
        out.append(("ca_asr_gpu_vram_total_mib", "GPU VRAM total in MiB.", total_mib, {}))
        out.append(("ca_asr_gpu_utilization_percent", "GPU utilization percent.", util_pct, {}))
    return out


# Optional OpenTelemetry tracing (graceful fallback to lightweight trace IDs)
_TRACER = None


def _get_tracer():
    global _TRACER
    if _TRACER is not None:
        return _TRACER
    try:
        from opentelemetry import trace
        if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
            try:
                from opentelemetry.sdk.resources import Resource
                from opentelemetry.sdk.trace import TracerProvider
                from opentelemetry.sdk.trace.export import BatchSpanProcessor
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
                provider = TracerProvider(resource=Resource.create({"service.name": "conferenceassistant-api"}))
                provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
                trace.set_tracer_provider(provider)
            except Exception:
                pass
        _TRACER = trace.get_tracer("conferenceassistant")
    except Exception:
        _TRACER = False
    return _TRACER


@contextmanager
def start_span(name: str, attributes: Optional[Dict[str, Any]] = None, traceparent: Optional[str] = None):
    """Yield a trace_id string inside an OpenTelemetry span when available."""
    tracer = _get_tracer()
    if tracer:
        with tracer.start_as_current_span(name, attributes=attributes or {}) as span:
            ctx = span.get_span_context()
            tid = f"{ctx.trace_id:032x}" if ctx and ctx.trace_id else uuid.uuid4().hex
            yield tid
            return
    if traceparent and len(traceparent.split("-")) >= 2 and len(traceparent.split("-")[1]) == 32:
        yield traceparent.split("-")[1]
    else:
        yield uuid.uuid4().hex
