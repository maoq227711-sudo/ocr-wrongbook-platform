"""双模式滑动窗口限流器：local 内存 LRU+TTL 防泄漏 + docker/redis 原子 Lua 分布式限流 + 受信任代理真实 IP 解析。"""

from abc import ABC, abstractmethod
from collections import OrderedDict, deque
from functools import lru_cache
import ipaddress
import logging
import threading
import time
import uuid
from typing import Any

from fastapi import Request

from app.core.config import get_settings
from app.core.response import BusinessException

logger = logging.getLogger(__name__)

ERR_RATE_LIMITED = 42901

# Redis 原子滑动窗口 Lua 脚本：单次 RTT 完成过期清理、计数判断、写入与 TTL 刷新，杜绝多 Worker 竞态
_REDIS_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_after = 1
    if oldest and oldest[2] then
        local oldest_ms = tonumber(oldest[2])
        local wait_ms = window_ms - (now_ms - oldest_ms)
        if wait_ms > 0 then
            retry_after = math.floor(wait_ms / 1000) + 1
        end
    end
    redis.call('PEXPIRE', key, math.floor(window_ms))
    return {0, retry_after}
end

redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, math.floor(window_ms))
return {1, 0}
"""


@lru_cache(maxsize=16)
def _parse_trusted_networks(raw: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """解析受信任反向代理 IP/CIDR 白名单。"""
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw.split(","):
        token = item.strip()
        if not token:
            continue
        try:
            nets.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("忽略无效的 TRUSTED_PROXY_IPS 配置项: %s", token)
    return tuple(nets)


def _is_trusted_proxy(host: str, networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]) -> bool:
    """判断连接来源 IP 是否位于受信任反向代理网段内。"""
    try:
        addr = ipaddress.ip_address(host.strip())
    except ValueError:
        return False
    return any(addr in net for net in networks)


def _is_valid_ip(candidate: str) -> bool:
    try:
        ipaddress.ip_address(candidate.strip())
        return True
    except ValueError:
        return False


def extract_client_ip(request: Request, trusted_proxies: str | None = None) -> str:
    """安全提取真实客户端 IP：仅当直连来源位于受信任代理白名单时解析 X-Forwarded-For / X-Real-IP。"""
    direct_host = (request.client.host if getattr(request, "client", None) else "") or "unknown"
    raw_trusted = trusted_proxies if trusted_proxies is not None else get_settings().TRUSTED_PROXY_IPS
    networks = _parse_trusted_networks(raw_trusted)

    if not _is_trusted_proxy(direct_host, networks):
        return direct_host

    headers = getattr(request, "headers", None) or {}
    xff = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For") or ""
    if xff:
        # 从右向左跳过受信任代理链，取最外层非受信任 IP（防止客户端在 XFF 最左伪造任意 IP 绕过限流）
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        for candidate in reversed(parts):
            if _is_valid_ip(candidate) and not _is_trusted_proxy(candidate, networks):
                return candidate
        # 若整条链路均为内网地址（如内网压测），退回最左侧合法 IP
        for candidate in parts:
            if _is_valid_ip(candidate):
                return candidate

    real_ip = (headers.get("x-real-ip") or headers.get("X-Real-IP") or "").strip()
    if real_ip and _is_valid_ip(real_ip):
        return real_ip
    return direct_host


class BaseRateLimiter(ABC):
    """统一限流器抽象接口。"""

    @property
    @abstractmethod
    def backend_name(self) -> str:
        """返回当前限流器后端标识。"""

    @abstractmethod
    def check_and_consume(self, bucket_key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """校验是否允许本次请求；返回 (是否放行, 若被限流需等待的秒数)。"""

    @property
    @abstractmethod
    def blocked_total(self) -> int:
        """累计触发限流拦截次数。"""

    @abstractmethod
    def reset(self) -> None:
        """清空限流状态（主要用于测试隔离）。"""


class LocalSlidingWindowRateLimiter(BaseRateLimiter):
    """线程安全本地滑动窗口限流器：带僵尸桶回收与最大桶数 LRU 上限，防高频随机 IP 内存泄漏。"""

    def __init__(self, max_buckets: int = 10000) -> None:
        self._max_buckets = max(16, int(max_buckets))
        self._lock = threading.Lock()
        # key -> (窗口时间戳队列, 过期截止 monotonic 时间)
        self._buckets: OrderedDict[str, tuple[deque[float], float]] = OrderedDict()
        self._blocked_total = 0
        self._ops = 0
        self._last_purge_at = 0.0

    @property
    def backend_name(self) -> str:
        return "local_lru_window"

    @property
    def bucket_count(self) -> int:
        with self._lock:
            return len(self._buckets)

    def _purge_expired_locked(self, now: float) -> None:
        expired_keys = [k for k, (q, exp) in self._buckets.items() if exp <= now or not q]
        for k in expired_keys:
            self._buckets.pop(k, None)

    def check_and_consume(self, bucket_key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        safe_limit = max(1, int(limit))
        safe_window = max(1, int(window_seconds))
        now = time.monotonic()
        cutoff = now - safe_window
        with self._lock:
            self._ops += 1
            # 惰性周期清理，且限制最小全表扫描间隔为 2 秒，防满桶下高频 O(N) 持锁
            if self._ops % 256 == 0 and (now - self._last_purge_at) >= 2.0:
                self._purge_expired_locked(now)
                self._last_purge_at = now

            entry = self._buckets.get(bucket_key)
            if entry is None:
                q: deque[float] = deque()
            else:
                q = entry[0]
                while q and q[0] <= cutoff:
                    q.popleft()

            if len(q) >= safe_limit:
                self._blocked_total += 1
                retry_after = max(1, int(safe_window - (now - q[0])) + 1) if q else 1
                self._buckets[bucket_key] = (q, now + safe_window)
                self._buckets.move_to_end(bucket_key)
                return False, retry_after

            q.append(now)
            self._buckets[bucket_key] = (q, now + safe_window)
            self._buckets.move_to_end(bucket_key)

            # 超出容量上限时仅在距上次全扫 >= 2 秒时做全量过期清理，其余直接 O(1) LRU 淘汰
            if len(self._buckets) > self._max_buckets:
                if (now - self._last_purge_at) >= 2.0:
                    self._purge_expired_locked(now)
                    self._last_purge_at = now
                while len(self._buckets) > self._max_buckets:
                    self._buckets.popitem(last=False)

            return True, 0

    @property
    def blocked_total(self) -> int:
        with self._lock:
            return self._blocked_total

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._blocked_total = 0
            self._ops = 0


class RedisSlidingWindowRateLimiter(BaseRateLimiter):
    """生产级 Redis 分布式滑动窗口限流器（基于 ZSET + register_script/EVALSHA 原子 Lua，多 Worker 强一致）。"""

    def __init__(self, redis_client: Any, key_prefix: str = "ocrwb:rl:") -> None:
        self._client = redis_client
        self._prefix = key_prefix
        self._lock = threading.Lock()
        self._blocked_total = 0
        self._lua_script = (
            redis_client.register_script(_REDIS_SLIDING_WINDOW_LUA)
            if hasattr(redis_client, "register_script")
            else None
        )

    @property
    def backend_name(self) -> str:
        return "redis_sliding_window"

    def check_and_consume(self, bucket_key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now_ms = int(time.time() * 1000)
        window_ms = max(1000, int(window_seconds * 1000))
        member = f"{now_ms}:{uuid.uuid4().hex[:8]}"
        redis_key = f"{self._prefix}{bucket_key}"
        try:
            if self._lua_script is not None:
                res = self._lua_script(keys=[redis_key], args=[now_ms, window_ms, int(limit), member])
            else:
                res = self._client.execute_command(
                    "EVAL", _REDIS_SLIDING_WINDOW_LUA, 1, redis_key, now_ms, window_ms, int(limit), member
                )
            allowed = bool(int(res[0]))
            retry_after = int(res[1]) if len(res) > 1 else 0
            if not allowed:
                with self._lock:
                    self._blocked_total += 1
                return False, max(1, retry_after)
            return True, 0
        except Exception as exc:
            logger.warning("Redis 限流执行失败，优雅降级放行以避免主链路雪崩: %s", exc)
            return True, 0

    @property
    def blocked_total(self) -> int:
        with self._lock:
            return self._blocked_total

    def reset(self) -> None:
        with self._lock:
            self._blocked_total = 0
        try:
            pattern = f"{self._prefix}*"
            if hasattr(self._client, "scan_iter"):
                batch: list[str] = []
                for k in self._client.scan_iter(match=pattern, count=200):
                    batch.append(k)
                    if len(batch) >= 200:
                        self._client.delete(*batch)
                        batch.clear()
                if batch:
                    self._client.delete(*batch)
        except Exception:
            pass


# 兼容历史别名
SlidingWindowRateLimiter = LocalSlidingWindowRateLimiter


@lru_cache
def get_rate_limiter() -> BaseRateLimiter:
    """获取当前运行模式对应的限流器单例（docker/redis 自动切 Redis 原子滑动窗口）。"""
    settings = get_settings()
    use_redis = settings.RATE_LIMIT_BACKEND == "redis" or (
        settings.RATE_LIMIT_BACKEND == "auto" and settings.CACHE_BACKEND == "redis"
    )
    if use_redis:
        try:
            import redis

            client = redis.Redis.from_url(settings.CACHE_REDIS_URL, decode_responses=True, socket_connect_timeout=2)
            return RedisSlidingWindowRateLimiter(client)
        except Exception as exc:
            logger.warning("初始化 Redis 限流器失败，回退至本地 LRU 限流器: %s", exc)
    return LocalSlidingWindowRateLimiter(max_buckets=settings.RATE_LIMIT_MAX_BUCKETS)


class _RateLimiterProxy:
    """模块级兼容代理，始终转发至当前活跃的 get_rate_limiter() 实例。"""

    @property
    def backend_name(self) -> str:
        return get_rate_limiter().backend_name

    @property
    def blocked_total(self) -> int:
        return get_rate_limiter().blocked_total

    def check_and_consume(self, bucket_key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        return get_rate_limiter().check_and_consume(bucket_key, limit, window_seconds)

    def reset(self) -> None:
        get_rate_limiter().reset()


rate_limiter = _RateLimiterProxy()


def enforce_rate_limit(
    request: Request,
    scope: str,
    limit: int,
    window_seconds: int = 60,
    tenant_id: str | None = None,
    user_id: int | None = None,
) -> None:
    """路由级限流守卫：已登录请求优先按租户+用户独立计桶（防校园网 NAT 误伤），未登录按受信任真实 IP 计桶。"""
    if not get_settings().RATE_LIMIT_ENABLED:
        return
    if tenant_id and user_id is not None:
        identity = f"t:{tenant_id}:u:{user_id}"
    else:
        identity = extract_client_ip(request)
    key = f"{scope}:{identity}"
    allowed, retry_after = get_rate_limiter().check_and_consume(key, limit=limit, window_seconds=window_seconds)
    if not allowed:
        raise BusinessException(
            f"请求过于频繁，请 {retry_after} 秒后再试",
            code=ERR_RATE_LIMITED,
            http_status=429,
        )
