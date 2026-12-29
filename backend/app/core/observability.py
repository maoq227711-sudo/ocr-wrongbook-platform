"""全链路可观测性模块：请求 ID 上下文注入、官方 prometheus_client 多进程指标聚合与 JSON 实时观测快照。"""

from __future__ import annotations

import math
import os
import threading
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

import psutil
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    multiprocess,
)
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging_config import reset_request_id, set_request_id

_PROCESS = psutil.Process()

# Prometheus 标准 HTTP 请求延迟分桶（秒）
_DURATION_BUCKETS: tuple[float, ...] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
PROMETHEUS_CONTENT_TYPE = CONTENT_TYPE_LATEST

# 专用单进程默认 Registry，避免与默认全局 Python GC 指标混杂并保持完整自定义指标集
_LOCAL_PROM_REGISTRY = CollectorRegistry()

_PROM_HTTP_REQUESTS = Counter(
    "ocr_http_requests_total",
    "Total number of HTTP API requests by method, route and status.",
    ["method", "route", "status"],
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_HTTP_ERRORS = Counter(
    "ocr_http_errors_total",
    "Total number of HTTP 5xx server error responses.",
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_HTTP_IN_FLIGHT = Gauge(
    "ocr_http_in_flight_requests",
    "Number of active in-flight HTTP API requests.",
    multiprocess_mode="livesum",
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_HTTP_DURATION = Histogram(
    "ocr_http_request_duration_seconds",
    "HTTP API request duration histogram in seconds.",
    buckets=_DURATION_BUCKETS,
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_OCR_FP_HITS = Counter(
    "ocr_fingerprint_cache_hits_total",
    "Total OCR SHA256 fingerprint cache hits.",
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_OCR_FP_MISSES = Counter(
    "ocr_fingerprint_cache_misses_total",
    "Total OCR SHA256 fingerprint cache misses.",
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_UPTIME = Gauge(
    "ocr_process_uptime_seconds",
    "Process uptime in seconds.",
    multiprocess_mode="livemax",
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_RSS_BYTES = Gauge(
    "ocr_process_resident_memory_bytes",
    "Process resident memory size in bytes.",
    multiprocess_mode="livesum",
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_CPU_PCT = Gauge(
    "ocr_process_cpu_percent",
    "Current process CPU usage percentage.",
    multiprocess_mode="livesum",
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_CACHE_HITS = Gauge(
    "ocr_cache_hits_total",
    "Total Cache-Aside hits.",
    multiprocess_mode="livesum",
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_CACHE_MISSES = Gauge(
    "ocr_cache_misses_total",
    "Total Cache-Aside misses.",
    multiprocess_mode="livesum",
    registry=_LOCAL_PROM_REGISTRY,
)
_PROM_RATE_LIMIT_BLOCKED = Gauge(
    "ocr_rate_limit_blocked_total",
    "Total requests rejected by sliding window rate limiter.",
    multiprocess_mode="livesum",
    registry=_LOCAL_PROM_REGISTRY,
)


def is_prometheus_multiprocess_enabled() -> bool:
    """检查当前进程是否启用了 PROMETHEUS_MULTIPROC_DIR 多进程指标共享目录。"""
    mp_dir = (os.environ.get("PROMETHEUS_MULTIPROC_DIR") or "").strip()
    return bool(mp_dir and Path(mp_dir).is_dir())


def mark_current_worker_dead() -> None:
    """Worker 退出时清理多进程 live gauge 临时文件，防止残留脏计数。"""
    if is_prometheus_multiprocess_enabled():
        try:
            multiprocess.mark_process_dead(os.getpid())
        except Exception:
            pass


class MetricsCollector:
    """全链路可观测指标采集器：同时维护最近窗口 JSON 快照与官方 prometheus_client 多进程/单进程指标。"""

    def __init__(self, max_samples: int = 1000) -> None:
        self._lock = threading.Lock()
        self._started_at = time.time()
        self._total_requests = 0
        self._error_requests = 0
        self._in_flight = 0
        self._latencies_ms: deque[float] = deque(maxlen=max_samples)
        self._recent_timestamps: deque[float] = deque(maxlen=5000)
        self._route_counts: dict[str, int] = defaultdict(int)
        self._route_latencies: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=200))
        self._recent_traces: deque[dict[str, Any]] = deque(maxlen=40)
        self._ocr_cache_hits = 0
        self._ocr_cache_misses = 0

    def on_request_start(self) -> None:
        with self._lock:
            self._in_flight += 1
        _PROM_HTTP_IN_FLIGHT.inc()

    def on_request_end(
        self,
        path: str,
        status_code: int,
        latency_ms: float,
        method: str = "GET",
        trace_id: str = "",
        route_template: str | None = None,
    ) -> None:
        now = time.time()
        # 优先使用 FastAPI 匹配路由模板，未命中路由（404 探测）统一归并至 /__unmatched__ 防止高基数 OOM
        if route_template:
            norm_path = route_template
        elif status_code == 404:
            norm_path = "/__unmatched__"
        else:
            norm_path = "/".join(":id" if seg.isdigit() else seg for seg in path.split("/"))

        dur_sec = max(0.0, latency_ms / 1000.0)
        method_up = method.upper()
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)
            self._total_requests += 1
            if status_code >= 500:
                self._error_requests += 1
            self._latencies_ms.append(latency_ms)
            self._recent_timestamps.append(now)
            self._route_counts[norm_path] += 1
            self._route_latencies[norm_path].append(latency_ms)
            self._recent_traces.appendleft(
                {
                    "trace_id": trace_id,
                    "method": method_up,
                    "path": path,
                    "status_code": status_code,
                    "latency_ms": latency_ms,
                    "timestamp": time.strftime("%H:%M:%S", time.localtime(now)),
                }
            )

        _PROM_HTTP_IN_FLIGHT.dec()
        _PROM_HTTP_REQUESTS.labels(method=method_up, route=norm_path, status=str(status_code)).inc()
        _PROM_HTTP_DURATION.observe(dur_sec)
        if status_code >= 500:
            _PROM_HTTP_ERRORS.inc()

    def record_ocr_fingerprint_hit(self) -> None:
        with self._lock:
            self._ocr_cache_hits += 1
        _PROM_OCR_FP_HITS.inc()

    def record_ocr_fingerprint_miss(self) -> None:
        with self._lock:
            self._ocr_cache_misses += 1
        _PROM_OCR_FP_MISSES.inc()

    @staticmethod
    def _percentile(values: list[float], p: float) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        idx = min(len(ordered) - 1, max(0, int(math.ceil((p / 100.0) * len(ordered))) - 1))
        return round(ordered[idx], 2)

    def snapshot(self) -> dict[str, Any]:
        """生成实时系统观测快照。"""
        now = time.time()
        with self._lock:
            lat_list = list(self._latencies_ms)
            while self._recent_timestamps and (now - self._recent_timestamps[0]) > 60.0:
                self._recent_timestamps.popleft()
            rpm_60s = len(self._recent_timestamps)

            top_routes = []
            for route, count in sorted(self._route_counts.items(), key=lambda x: x[1], reverse=True)[:10]:
                rlats = list(self._route_latencies[route])
                avg_l = round(sum(rlats) / len(rlats), 2) if rlats else 0.0
                top_routes.append(
                    {
                        "route": route,
                        "count": count,
                        "avg_ms": avg_l,
                        "p95_ms": self._percentile(rlats, 95),
                    }
                )

            ocr_total = self._ocr_cache_hits + self._ocr_cache_misses
            ocr_hit_rate = round((self._ocr_cache_hits / ocr_total) * 100.0, 2) if ocr_total > 0 else 0.0

            return {
                "uptime_seconds": int(now - self._started_at),
                "multiprocess_prometheus": is_prometheus_multiprocess_enabled(),
                "total_requests": self._total_requests,
                "error_requests": self._error_requests,
                "in_flight_requests": self._in_flight,
                "requests_last_60s": rpm_60s,
                "qps_1m": round(rpm_60s / 60.0, 2),
                "latency_ms": {
                    "avg": round(sum(lat_list) / len(lat_list), 2) if lat_list else 0.0,
                    "p50": self._percentile(lat_list, 50),
                    "p95": self._percentile(lat_list, 95),
                    "p99": self._percentile(lat_list, 99),
                },
                "ocr_fingerprint_cache": {
                    "hits": self._ocr_cache_hits,
                    "misses": self._ocr_cache_misses,
                    "hit_rate_percent": ocr_hit_rate,
                },
                "process_resources": {
                    "memory_rss_mb": round(_PROCESS.memory_info().rss / (1024 * 1024), 1),
                    "cpu_percent": round(_PROCESS.cpu_percent(interval=None), 1),
                    "threads": _PROCESS.num_threads(),
                },
                "top_routes": top_routes,
                "recent_traces": list(self._recent_traces)[:20],
            }

    def _refresh_runtime_gauges(
        self,
        cache_stats: dict[str, Any] | None = None,
        rate_limit_blocked: int = 0,
    ) -> None:
        now = time.time()
        _PROM_UPTIME.set(max(0, int(now - self._started_at)))
        _PROM_RSS_BYTES.set(int(_PROCESS.memory_info().rss))
        _PROM_CPU_PCT.set(round(float(_PROCESS.cpu_percent(interval=None)), 2))
        _PROM_CACHE_HITS.set(int((cache_stats or {}).get("hits", 0)))
        _PROM_CACHE_MISSES.set(int((cache_stats or {}).get("misses", 0)))
        _PROM_RATE_LIMIT_BLOCKED.set(int(rate_limit_blocked))

    def render_prometheus_multiprocess(self, multiproc_dir: str | None = None) -> str:
        """从 PROMETHEUS_MULTIPROC_DIR 聚合多 Worker 进程共享指标并输出标准 Prometheus 0.0.4 文本。"""
        target_dir = (multiproc_dir or os.environ.get("PROMETHEUS_MULTIPROC_DIR") or "").strip()
        if not target_dir or not Path(target_dir).is_dir():
            raise ValueError("未配置有效的 PROMETHEUS_MULTIPROC_DIR 目录")
        registry = CollectorRegistry(support_collectors_without_names=True)
        multiprocess.MultiProcessCollector(registry, path=target_dir)
        return generate_latest(registry).decode("utf-8")

    def render_prometheus(
        self,
        cache_stats: dict[str, Any] | None = None,
        rate_limit_blocked: int = 0,
    ) -> str:
        """生成符合 Prometheus Text Exposition Format 0.0.4 的标准监控文本（多 Worker 时自动聚合全进程指标）。"""
        self._refresh_runtime_gauges(cache_stats=cache_stats, rate_limit_blocked=rate_limit_blocked)
        if is_prometheus_multiprocess_enabled():
            return self.render_prometheus_multiprocess()
        return generate_latest(_LOCAL_PROM_REGISTRY).decode("utf-8")


metrics_collector = MetricsCollector()


class ObservabilityMiddleware:
    """纯 ASGI 全链路观测中间件：自动注入 X-Request-ID（含日志 ContextVar）与耗时响应头并采集指标。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        req_headers = dict(scope.get("headers") or [])
        raw_req_id = req_headers.get(b"x-request-id")
        if raw_req_id:
            cleaned_id = "".join(ch for ch in raw_req_id.decode("latin1").strip() if ch.isalnum() or ch in "-_.")[:64]
            req_id = cleaned_id or uuid.uuid4().hex[:16]
        else:
            req_id = uuid.uuid4().hex[:16]
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["request_id"] = req_id

        req_id_token = set_request_id(req_id)

        path = str(scope.get("path") or "")
        method = str(scope.get("method") or "GET").upper()
        is_api = path.startswith("/api/")
        start = time.perf_counter()
        if is_api:
            metrics_collector.on_request_start()

        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 200))
                elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = req_id
                headers["X-Response-Time-Ms"] = str(elapsed_ms)
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            reset_request_id(req_id_token)
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            if is_api:
                matched_route = scope.get("route")
                route_path = getattr(matched_route, "path", None)
                # 排除通配符 SPA 兜底路由，确保未命中 API 探测归并至 /__unmatched__
                if not route_path or "{full_path" in str(route_path):
                    route_path = "/__unmatched__" if status_code == 404 else None
                metrics_collector.on_request_end(
                    path,
                    status_code,
                    elapsed_ms,
                    method=method,
                    trace_id=req_id,
                    route_template=route_path,
                )
