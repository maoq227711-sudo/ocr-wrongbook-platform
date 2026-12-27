"""全链路可观测性模块：请求 ID 注入、接口耗时追踪、P50/P95/P99 延迟与系统资源实时统计。"""

import math
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Any

import psutil
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_PROCESS = psutil.Process()

# Prometheus 标准 HTTP 请求延迟分桶（秒）
_DURATION_BUCKETS: tuple[float, ...] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _escape_prom_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class MetricsCollector:
    """轻量级可观测指标采集器：支持最近 1000 次请求分位数 JSON 快照与标准 Prometheus 0.0.4 文本暴露。"""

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
        # Prometheus 维度计数器与延迟直方图累加器
        self._labeled_requests: dict[tuple[str, str, str], int] = defaultdict(int)
        self._duration_bucket_counts: dict[float, int] = {b: 0 for b in _DURATION_BUCKETS}
        self._duration_sum_sec: float = 0.0
        self._duration_count: int = 0

    def on_request_start(self) -> None:
        with self._lock:
            self._in_flight += 1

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
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)
            self._total_requests += 1
            if status_code >= 500:
                self._error_requests += 1
            self._latencies_ms.append(latency_ms)
            self._recent_timestamps.append(now)
            # 优先使用 FastAPI 匹配路由模板，未命中路由（404 探测）统一归并至 /__unmatched__ 防止高基数 OOM
            if route_template:
                norm_path = route_template
            elif status_code == 404:
                norm_path = "/__unmatched__"
            else:
                norm_path = "/".join(":id" if seg.isdigit() else seg for seg in path.split("/"))
            self._route_counts[norm_path] += 1
            self._route_latencies[norm_path].append(latency_ms)
            self._labeled_requests[(method.upper(), norm_path, str(status_code))] += 1
            dur_sec = max(0.0, latency_ms / 1000.0)
            self._duration_sum_sec += dur_sec
            self._duration_count += 1
            for bound in _DURATION_BUCKETS:
                if dur_sec <= bound:
                    self._duration_bucket_counts[bound] += 1
            self._recent_traces.appendleft(
                {
                    "trace_id": trace_id,
                    "method": method,
                    "path": path,
                    "status_code": status_code,
                    "latency_ms": latency_ms,
                    "timestamp": time.strftime("%H:%M:%S", time.localtime(now)),
                }
            )

    def record_ocr_fingerprint_hit(self) -> None:
        with self._lock:
            self._ocr_cache_hits += 1

    def record_ocr_fingerprint_miss(self) -> None:
        with self._lock:
            self._ocr_cache_misses += 1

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

    def render_prometheus(
        self,
        cache_stats: dict[str, Any] | None = None,
        rate_limit_blocked: int = 0,
    ) -> str:
        """生成符合 Prometheus Text Exposition Format 0.0.4 的标准监控文本。"""
        now = time.time()
        with self._lock:
            uptime = max(0, int(now - self._started_at))
            in_flight = self._in_flight
            error_total = self._error_requests
            ocr_hits = self._ocr_cache_hits
            ocr_misses = self._ocr_cache_misses
            labeled_items = sorted(self._labeled_requests.items())
            bucket_counts = dict(self._duration_bucket_counts)
            dur_sum = self._duration_sum_sec
            dur_count = self._duration_count

        rss_bytes = int(_PROCESS.memory_info().rss)
        cpu_pct = round(float(_PROCESS.cpu_percent(interval=None)), 2)
        cache_hits = int((cache_stats or {}).get("hits", 0))
        cache_misses = int((cache_stats or {}).get("misses", 0))

        lines: list[str] = [
            "# HELP ocr_process_uptime_seconds Process uptime in seconds.",
            "# TYPE ocr_process_uptime_seconds gauge",
            f"ocr_process_uptime_seconds {uptime}",
            "# HELP ocr_process_resident_memory_bytes Process resident memory size in bytes.",
            "# TYPE ocr_process_resident_memory_bytes gauge",
            f"ocr_process_resident_memory_bytes {rss_bytes}",
            "# HELP ocr_process_cpu_percent Current process CPU usage percentage.",
            "# TYPE ocr_process_cpu_percent gauge",
            f"ocr_process_cpu_percent {cpu_pct}",
            "# HELP ocr_http_in_flight_requests Number of active in-flight HTTP API requests.",
            "# TYPE ocr_http_in_flight_requests gauge",
            f"ocr_http_in_flight_requests {in_flight}",
            "# HELP ocr_http_errors_total Total number of HTTP 5xx server error responses.",
            "# TYPE ocr_http_errors_total counter",
            f"ocr_http_errors_total {error_total}",
            "# HELP ocr_http_requests_total Total number of HTTP API requests by method, route and status.",
            "# TYPE ocr_http_requests_total counter",
        ]
        for (method, route, status), count in labeled_items:
            m_esc = _escape_prom_label(method)
            r_esc = _escape_prom_label(route)
            s_esc = _escape_prom_label(status)
            lines.append(f'ocr_http_requests_total{{method="{m_esc}",route="{r_esc}",status="{s_esc}"}} {count}')

        lines.extend(
            [
                "# HELP ocr_http_request_duration_seconds HTTP API request duration histogram in seconds.",
                "# TYPE ocr_http_request_duration_seconds histogram",
            ]
        )
        for bound in _DURATION_BUCKETS:
            lines.append(f'ocr_http_request_duration_seconds_bucket{{le="{bound}"}} {bucket_counts[bound]}')
        lines.append(f'ocr_http_request_duration_seconds_bucket{{le="+Inf"}} {dur_count}')
        lines.append(f"ocr_http_request_duration_seconds_sum {dur_sum:.6f}")
        lines.append(f"ocr_http_request_duration_seconds_count {dur_count}")

        lines.extend(
            [
                "# HELP ocr_cache_hits_total Total Cache-Aside hits.",
                "# TYPE ocr_cache_hits_total counter",
                f"ocr_cache_hits_total {cache_hits}",
                "# HELP ocr_cache_misses_total Total Cache-Aside misses.",
                "# TYPE ocr_cache_misses_total counter",
                f"ocr_cache_misses_total {cache_misses}",
                "# HELP ocr_fingerprint_cache_hits_total Total OCR SHA256 fingerprint cache hits.",
                "# TYPE ocr_fingerprint_cache_hits_total counter",
                f"ocr_fingerprint_cache_hits_total {ocr_hits}",
                "# HELP ocr_fingerprint_cache_misses_total Total OCR SHA256 fingerprint cache misses.",
                "# TYPE ocr_fingerprint_cache_misses_total counter",
                f"ocr_fingerprint_cache_misses_total {ocr_misses}",
                "# HELP ocr_rate_limit_blocked_total Total requests rejected by sliding window rate limiter.",
                "# TYPE ocr_rate_limit_blocked_total counter",
                f"ocr_rate_limit_blocked_total {int(rate_limit_blocked)}",
            ]
        )
        return "\n".join(lines) + "\n"


metrics_collector = MetricsCollector()


class ObservabilityMiddleware:
    """纯 ASGI 全链路观测中间件：自动注入 X-Request-ID 与 X-Response-Time-Ms 并采集接口指标（零 SSE 缓冲）。"""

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
