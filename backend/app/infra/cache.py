"""双模式高并发缓存抽象层（Cache-Aside 模式）：线程安全本地 LRU+TTL 缓存 + 生产 Redis 适配器。"""

import json
import logging
import threading
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from functools import lru_cache
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class CacheBackend(ABC):
    """统一缓存接口，支撑热点查询加速、OCR 结果指纹去重与精准前缀失效。"""

    @abstractmethod
    def get_json(self, key: str) -> Any | None:
        """读取 JSON 缓存对象，未命中或过期返回 None。"""

    @abstractmethod
    def set_json(self, key: str, value: Any, ttl_seconds: int = 300) -> None:
        """写入 JSON 缓存对象并设置过期时间（秒）。"""

    @abstractmethod
    def delete(self, key: str) -> None:
        """精确删除单个缓存键。"""

    @abstractmethod
    def delete_prefix(self, prefix: str) -> int:
        """按前缀批量失效缓存（用于写库后保证缓存与数据库一致性），返回清理条数。"""

    @abstractmethod
    def clear_all(self) -> None:
        """清空全部缓存（主要用于测试与压测基线对比）。"""

    @abstractmethod
    def stats(self) -> dict[str, Any]:
        """返回缓存运行指标：后端类型、条目数、命中/未命中次数与命中率。"""


class LocalTTLCache(CacheBackend):
    """线程安全进程内 LRU + TTL 缓存（零外部依赖，适配 8GB 内存单机与断网答辩模式）。"""

    def __init__(self, max_entries: int = 2048):
        self._max_entries = max(64, max_entries)
        self._lock = threading.RLock()
        self._store: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._evictions = 0

    def _purge_expired_locked(self, now: float) -> None:
        expired = [k for k, (exp, _) in self._store.items() if exp <= now]
        for k in expired:
            self._store.pop(k, None)

    def get_json(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self._misses += 1
                return None
            exp, raw = entry
            if exp <= now:
                self._store.pop(key, None)
                self._misses += 1
                return None
            # 命中后移至队尾维护 LRU 顺序
            self._store.move_to_end(key)
            self._hits += 1
            return json.loads(raw)

    def set_json(self, key: str, value: Any, ttl_seconds: int = 300) -> None:
        raw = json.dumps(value, ensure_ascii=False)
        exp = time.monotonic() + max(1, ttl_seconds)
        with self._lock:
            self._store[key] = (exp, raw)
            self._store.move_to_end(key)
            if len(self._store) > self._max_entries:
                self._purge_expired_locked(time.monotonic())
                while len(self._store) > self._max_entries:
                    self._store.popitem(last=False)
                    self._evictions += 1

    def delete(self, key: str) -> None:
        with self._lock:
            self._store.pop(key, None)

    def delete_prefix(self, prefix: str) -> int:
        with self._lock:
            targets = [k for k in self._store if k.startswith(prefix)]
            for k in targets:
                self._store.pop(k, None)
            return len(targets)

    def clear_all(self) -> None:
        with self._lock:
            self._store.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            self._purge_expired_locked(time.monotonic())
            total = self._hits + self._misses
            hit_rate = round((self._hits / total) * 100.0, 2) if total > 0 else 0.0
            return {
                "backend": "local_lru_ttl",
                "entries": len(self._store),
                "max_entries": self._max_entries,
                "hits": self._hits,
                "misses": self._misses,
                "evictions": self._evictions,
                "hit_rate_percent": hit_rate,
            }


class RedisCacheBackend(CacheBackend):
    """生产模式 Redis 分布式缓存实现（支持多 Worker 实例共享缓存与 OCR 指纹）。"""

    def __init__(self, redis_url: str, key_prefix: str = "ocrwb:"):
        import redis

        self._client = redis.Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2)
        self._prefix = key_prefix
        self._hits = 0
        self._misses = 0

    def _k(self, key: str) -> str:
        return f"{self._prefix}{key}"

    def get_json(self, key: str) -> Any | None:
        try:
            raw = self._client.get(self._k(key))
            if raw is None:
                self._misses += 1
                return None
            self._hits += 1
            return json.loads(raw)
        except Exception as exc:
            logger.warning("Redis 读取失败，自动回源数据库: %s", exc)
            self._misses += 1
            return None

    def set_json(self, key: str, value: Any, ttl_seconds: int = 300) -> None:
        try:
            self._client.setex(self._k(key), max(1, ttl_seconds), json.dumps(value, ensure_ascii=False))
        except Exception as exc:
            logger.warning("Redis 写入失败（忽略不影响主链路）: %s", exc)

    def delete(self, key: str) -> None:
        try:
            self._client.delete(self._k(key))
        except Exception:
            pass

    def delete_prefix(self, prefix: str) -> int:
        deleted = 0
        try:
            pattern = f"{self._k(prefix)}*"
            batch: list[str] = []
            for k in self._client.scan_iter(match=pattern, count=200):
                batch.append(k)
                if len(batch) >= 200:
                    deleted += int(self._client.delete(*batch))
                    batch.clear()
            if batch:
                deleted += int(self._client.delete(*batch))
        except Exception as exc:
            logger.warning("Redis 前缀失效失败: %s", exc)
        return deleted

    def clear_all(self) -> None:
        self.delete_prefix("")

    def stats(self) -> dict[str, Any]:
        total = self._hits + self._misses
        hit_rate = round((self._hits / total) * 100.0, 2) if total > 0 else 0.0
        entries = 0
        try:
            entries = int(self._client.dbsize())
        except Exception:
            pass
        return {
            "backend": "redis",
            "entries": entries,
            "max_entries": -1,
            "hits": self._hits,
            "misses": self._misses,
            "evictions": 0,
            "hit_rate_percent": hit_rate,
        }


@lru_cache
def get_cache() -> CacheBackend:
    """返回全局缓存单例（local 模式使用线程安全 LRU+TTL，docker/redis 模式连接 Redis）。"""
    settings = get_settings()
    if settings.CACHE_BACKEND == "redis":
        return RedisCacheBackend(settings.CACHE_REDIS_URL)
    return LocalTTLCache(max_entries=settings.CACHE_MAX_ENTRIES)


def invalidate_user_analytics_cache(user_id: int, tenant_id: str | None = None) -> None:
    """Cache-Aside 写后失效策略：错题或复习变更时仅精准清理该用户与所属租户的学情/班级排行缓存。"""
    cache = get_cache()
    cache.delete_prefix(f"analytics:overview:{user_id}:")
    if tenant_id and tenant_id.strip():
        clean_tid = tenant_id.strip().lower()
        cache.delete_prefix(f"analytics:class_top:{clean_tid}:")
        cache.delete_prefix("analytics:class_top:GLOBAL:")
    else:
        cache.delete_prefix("analytics:class_top:")


def invalidate_tags_cache(tenant_id: str | None = None) -> None:
    """知识点标签增删时按租户精准失效标签树缓存（平台模板变更时清理全部）。"""
    cache = get_cache()
    if tenant_id and tenant_id.strip():
        clean_tid = tenant_id.strip().lower()
        cache.delete_prefix(f"tags:{clean_tid}:")
        cache.delete_prefix("tags:ADMIN:")
    else:
        cache.delete_prefix("tags:")
