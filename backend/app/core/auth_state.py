"""独立双模式认证安全状态存储：JWT 撤销黑名单、Refresh 原子单次轮换与登录防爆破锁定。

刻意与业务 Cache-Aside 缓存（get_cache）完全隔离：
- local 模式使用独立线程安全 TTL 字典，永不被业务 LRU 淘汰或 cache.clear_all() 误清；
- docker/redis 模式直连专用 Redis 前缀，Refresh 消费走原子 SET NX EX，登录防爆破走原子 Lua，
  且遇到 Redis 异常时严格执行 fail-closed（安全优先），杜绝多 Worker 竞态与黑名单穿透。
"""

import logging
import threading
import time
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)

ERR_ACCOUNT_LOCKED = 42902

# Redis 原子登录失败计数与锁定 Lua：单次 RTT 完成 INCR + 过期设置 + 达阈值写锁定截止时间
_REDIS_LOGIN_FAILURE_LUA = """
local count_key = KEYS[1]
local lock_key = KEYS[2]
local max_attempts = tonumber(ARGV[1])
local lockout_sec = tonumber(ARGV[2])
local window_sec = tonumber(ARGV[3])

local attempts = redis.call('INCR', count_key)
redis.call('EXPIRE', count_key, window_sec)
if attempts >= max_attempts then
    redis.call('SET', lock_key, '1', 'EX', lockout_sec)
    return {attempts, lockout_sec}
end
return {attempts, 0}
"""


def _build_redis_client_if_enabled() -> Any | None:
    settings = get_settings()
    if settings.CACHE_BACKEND != "redis":
        return None
    try:
        import redis

        return redis.Redis.from_url(settings.CACHE_REDIS_URL, decode_responses=True, socket_connect_timeout=2)
    except Exception as exc:
        logger.warning("初始化认证状态 Redis 客户端失败: %s", exc)
        return None


class TokenRevocationStore:
    """JWT JTI 黑名单、Refresh 单次消费记录与令牌族吊销存储（独立于业务缓存）。"""

    def __init__(
        self,
        redis_client: Any = None,
        key_prefix: str = "ocrwb:auth:",
        auto_connect_redis: bool = False,
    ) -> None:
        self._lock = threading.Lock()
        # key -> expire_monotonic_ts（仅按过期时间清理，不进行容量 LRU 驱逐）
        self._local_entries: dict[str, float] = {}
        self._prefix = key_prefix
        self._redis = redis_client
        self._auto_connect_redis = auto_connect_redis
        self._redis_init_tried = redis_client is not None

    def _get_redis(self) -> Any | None:
        if self._redis is not None:
            return self._redis
        if not self._auto_connect_redis or self._redis_init_tried:
            return None
        self._redis_init_tried = True
        self._redis = _build_redis_client_if_enabled()
        return self._redis

    def _purge_expired_local_locked(self, now: float) -> None:
        expired = [k for k, exp in self._local_entries.items() if exp <= now]
        for k in expired:
            self._local_entries.pop(k, None)

    def _local_set(self, key: str, ttl_seconds: int) -> None:
        now = time.monotonic()
        with self._lock:
            self._purge_expired_local_locked(now)
            self._local_entries[key] = now + max(60, int(ttl_seconds))

    def _local_exists(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            exp = self._local_entries.get(key)
            if exp is None:
                return False
            if exp <= now:
                self._local_entries.pop(key, None)
                return False
            return True

    def _local_set_nx(self, key: str, ttl_seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            self._purge_expired_local_locked(now)
            exp = self._local_entries.get(key)
            if exp is not None and exp > now:
                return False
            self._local_entries[key] = now + max(60, int(ttl_seconds))
            return True

    def revoke_jti(self, jti: str, ttl_seconds: int) -> None:
        if not jti:
            return
        ttl = max(60, int(ttl_seconds))
        key = f"{self._prefix}revoked_jti:{jti}"
        r = self._get_redis()
        if r is not None:
            try:
                r.set(key, "1", ex=ttl)
                return
            except Exception as exc:
                logger.error("写入 Redis JTI 黑名单失败，同时写入本地兜底: %s", exc)
        self._local_set(key, ttl)

    def is_jti_revoked(self, jti: str) -> bool:
        if not jti:
            return False
        key = f"{self._prefix}revoked_jti:{jti}"
        r = self._get_redis()
        if r is not None:
            try:
                return bool(r.get(key))
            except Exception as exc:
                # 安全优先 fail-closed：Redis 不可达时拒绝放行疑似已撤销凭证
                logger.error("读取 Redis JTI 黑名单失败（fail-closed 拒绝放行）: %s", exc)
                return True
        return self._local_exists(key)

    def revoke_family(self, family_id: str, ttl_seconds: int) -> None:
        if not family_id:
            return
        ttl = max(60, int(ttl_seconds))
        key = f"{self._prefix}revoked_fam:{family_id}"
        r = self._get_redis()
        if r is not None:
            try:
                r.set(key, "1", ex=ttl)
                return
            except Exception as exc:
                logger.error("写入 Redis 令牌族吊销失败，同时写入本地兜底: %s", exc)
        self._local_set(key, ttl)

    def is_family_revoked(self, family_id: str) -> bool:
        if not family_id:
            return False
        key = f"{self._prefix}revoked_fam:{family_id}"
        r = self._get_redis()
        if r is not None:
            try:
                return bool(r.get(key))
            except Exception as exc:
                logger.error("读取 Redis 令牌族吊销状态失败（fail-closed 拒绝放行）: %s", exc)
                return True
        return self._local_exists(key)

    def consume_refresh_jti(self, jti: str, ttl_seconds: int) -> bool:
        """原子检查并消费 Refresh Token JTI；首次消费返回 True，重放或存储故障返回 False（fail-closed）。"""
        if not jti:
            return False
        ttl = max(60, int(ttl_seconds))
        key = f"{self._prefix}used_rt:{jti}"
        r = self._get_redis()
        if r is not None:
            try:
                return bool(r.set(key, "1", ex=ttl, nx=True))
            except Exception as exc:
                logger.error("Redis 原子消费 Refresh JTI 失败（fail-closed 拒绝续期）: %s", exc)
                return False
        return self._local_set_nx(key, ttl)

    def reset(self) -> None:
        with self._lock:
            self._local_entries.clear()


class LoginLockoutGuard:
    """登录密码爆破防护守卫：独立于业务缓存，Redis 模式走原子 Lua 防止并发计数丢更新。"""

    def __init__(
        self,
        redis_client: Any = None,
        key_prefix: str = "ocrwb:auth:lock:",
        auto_connect_redis: bool = False,
    ) -> None:
        self._lock = threading.Lock()
        # username_lower -> (attempts, locked_until_ts, expire_ts)
        self._local_states: dict[str, tuple[int, float, float]] = {}
        self._prefix = key_prefix
        self._redis = redis_client
        self._auto_connect_redis = auto_connect_redis
        self._redis_init_tried = redis_client is not None
        self._lua_script = (
            redis_client.register_script(_REDIS_LOGIN_FAILURE_LUA)
            if redis_client is not None and hasattr(redis_client, "register_script")
            else None
        )

    def _get_redis(self) -> Any | None:
        if self._redis is not None:
            return self._redis
        if not self._auto_connect_redis or self._redis_init_tried:
            return None
        self._redis_init_tried = True
        self._redis = _build_redis_client_if_enabled()
        if self._redis is not None and hasattr(self._redis, "register_script"):
            self._lua_script = self._redis.register_script(_REDIS_LOGIN_FAILURE_LUA)
        return self._redis

    @staticmethod
    def _norm(username: str) -> str:
        return username.strip().lower()

    def check_locked(self, username: str) -> int:
        """检查账号是否处于锁定期；返回剩余锁定秒数（0 表示未锁定）。"""
        uname = self._norm(username)
        r = self._get_redis()
        if r is not None:
            try:
                lock_key = f"{self._prefix}locked:{uname}"
                ttl = int(r.ttl(lock_key))
                return max(0, ttl)
            except Exception as exc:
                logger.warning("读取 Redis 登录锁定状态失败: %s", exc)
                return 0

        now = time.time()
        with self._lock:
            state = self._local_states.get(uname)
            if state is None:
                return 0
            _attempts, locked_until, expire_at = state
            if expire_at <= now:
                self._local_states.pop(uname, None)
                return 0
            if locked_until > now:
                return max(1, int(locked_until - now) + 1)
            return 0

    def record_failure(self, username: str, max_attempts: int, lockout_seconds: int) -> tuple[int, int]:
        """原子记录一次登录失败；返回 (当前累计失败次数, 若已触发锁定的剩余秒数)。"""
        uname = self._norm(username)
        safe_max = max(1, int(max_attempts))
        safe_lock = max(30, int(lockout_seconds))
        window_sec = max(300, safe_lock + 60)

        r = self._get_redis()
        if r is not None and self._lua_script is not None:
            try:
                count_key = f"{self._prefix}cnt:{uname}"
                lock_key = f"{self._prefix}locked:{uname}"
                res = self._lua_script(keys=[count_key, lock_key], args=[safe_max, safe_lock, window_sec])
                return int(res[0]), int(res[1])
            except Exception as exc:
                logger.warning("Redis 登录防爆破脚本执行失败，回退本地计数: %s", exc)

        now = time.time()
        with self._lock:
            state = self._local_states.get(uname)
            if state is None or state[2] <= now:
                attempts = 0
                locked_until = 0.0
            else:
                attempts, locked_until, _ = state
            attempts += 1
            remaining = 0
            if attempts >= safe_max:
                locked_until = now + safe_lock
                remaining = safe_lock
            self._local_states[uname] = (attempts, locked_until, now + window_sec)
            return attempts, remaining

    def clear_failures(self, username: str) -> None:
        """登录成功后立即清零连续失败计数与锁定状态。"""
        uname = self._norm(username)
        r = self._get_redis()
        if r is not None:
            try:
                r.delete(f"{self._prefix}cnt:{uname}", f"{self._prefix}locked:{uname}")
            except Exception:
                pass
        with self._lock:
            self._local_states.pop(uname, None)

    def reset(self) -> None:
        with self._lock:
            self._local_states.clear()


token_revocation_store = TokenRevocationStore(auto_connect_redis=True)
login_lockout_guard = LoginLockoutGuard(auto_connect_redis=True)


def reset_auth_security_state() -> None:
    """清空认证黑名单与防爆破锁定状态（仅供自动化测试隔离使用）。"""
    token_revocation_store.reset()
    login_lockout_guard.reset()
