"""滑动窗口限流器：保护认证、OCR 推理与 AI 助教等高消耗接口免受突发流量冲击。"""

import threading
import time
from collections import defaultdict, deque

from fastapi import Request

from app.core.config import get_settings
from app.core.response import BusinessException

ERR_RATE_LIMITED = 42901


class SlidingWindowRateLimiter:
    """线程安全滑动窗口限流器，支持按客户端 IP + 业务分组独立计数。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._blocked_total = 0

    def check_and_consume(self, bucket_key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """校验是否允许本次请求；返回 (是否放行, 若被限流需等待的秒数)。"""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            q = self._buckets[bucket_key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                self._blocked_total += 1
                retry_after = max(1, int(window_seconds - (now - q[0])) + 1)
                return False, retry_after
            q.append(now)
            return True, 0

    @property
    def blocked_total(self) -> int:
        with self._lock:
            return self._blocked_total

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._blocked_total = 0


rate_limiter = SlidingWindowRateLimiter()


def enforce_rate_limit(
    request: Request,
    scope: str,
    limit: int,
    window_seconds: int = 60,
    tenant_id: str | None = None,
    user_id: int | None = None,
) -> None:
    """路由级限流守卫：已登录请求优先按租户+用户独立计桶（防校园网 NAT 误伤），未登录按 IP 计桶。"""
    if not get_settings().RATE_LIMIT_ENABLED:
        return
    if tenant_id and user_id is not None:
        identity = f"t:{tenant_id}:u:{user_id}"
    else:
        identity = request.client.host if request.client else "unknown"
    key = f"{scope}:{identity}"
    allowed, retry_after = rate_limiter.check_and_consume(key, limit=limit, window_seconds=window_seconds)
    if not allowed:
        raise BusinessException(
            f"请求过于频繁，请 {retry_after} 秒后再试",
            code=ERR_RATE_LIMITED,
            http_status=429,
        )
