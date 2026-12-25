"""全链路可观测性模块：请求 ID 注入、接口耗时追踪、P50/P95/P99 延迟与系统资源实时统计。"""

import math
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Any

import psutil
from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

_PROCESS = psutil.Process()


class MetricsCollector:
    """轻量级内存时序指标采集器（支持最近 1000 次请求延迟分位数与近 60 秒 QPS 计算）。"""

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

    def on_request_end(
        self,
        path: str,
        status_code: int,
        latency_ms: float,
        method: str = "GET",
        trace_id: str = "",
    ) -> None:
        now = time.time()
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)
            self._total_requests += 1
            if status_code >= 500:
                self._error_requests += 1
            self._latencies_ms.append(latency_ms)
            self._recent_timestamps.append(now)
            # 归并带数字 ID 的路径便于按接口维度统计（如 /api/v1/questions/12 -> /api/v1/questions/:id）
            norm_path = "/".join(":id" if seg.isdigit() else seg for seg in path.split("/"))
            self._route_counts[norm_path] += 1
            self._route_latencies[norm_path].append(latency_ms)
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


metrics_collector = MetricsCollector()


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """全链路观测中间件：自动注入 X-Request-ID 与 X-Response-Time-Ms 并采集接口指标。"""

    async def dispatch(self, request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        request.state.request_id = req_id
        is_api = request.url.path.startswith("/api/")
        start = time.perf_counter()
        if is_api:
            metrics_collector.on_request_start()

        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            response.headers["X-Request-ID"] = req_id
            response.headers["X-Response-Time-Ms"] = str(elapsed_ms)
            return response
        finally:
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            if is_api:
                metrics_collector.on_request_end(
                    request.url.path,
                    status_code,
                    elapsed_ms,
                    method=request.method,
                    trace_id=req_id,
                )
