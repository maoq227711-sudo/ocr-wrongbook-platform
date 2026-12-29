"""v1.5.0 生产级架构加固测试：分布式限流、可信代理真实 IP、Redis 会话同步、Prometheus 指标与安全基线。"""

from types import SimpleNamespace
from typing import Any

import pytest


class _FakeRedisForRateLimit:
    """轻量内存 Redis 模拟器：支持 register_script（EVALSHA）与异常注入。"""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.zsets: dict[str, dict[str, float]] = {}
        self.ttls: dict[str, int] = {}
        self.eval_calls = 0

    def register_script(self, script: str) -> Any:
        def _runner(keys: list[str], args: list[Any]) -> list[int]:
            return self._exec_lua(script, keys[0], *args)

        return _runner

    def _exec_lua(self, _script: str, key: str, *args: Any) -> list[int]:
        if self.fail:
            raise RuntimeError("simulated redis connection error")
        self.eval_calls += 1
        now_ms = float(args[0])
        window_ms = float(args[1])
        limit = int(args[2])
        member = str(args[3])

        bucket = self.zsets.setdefault(key, {})
        cutoff = now_ms - window_ms
        expired = [m for m, score in bucket.items() if score <= cutoff]
        for m in expired:
            del bucket[m]

        if len(bucket) >= limit:
            oldest = min(bucket.values())
            retry_ms = max(1000.0, window_ms - (now_ms - oldest))
            retry_after = max(1, int(retry_ms // 1000) + 1)
            return [0, retry_after]

        bucket[member] = now_ms
        self.ttls[key] = int(window_ms)
        return [1, 0]


def _make_fake_request(client_host: str, headers: dict[str, str] | None = None) -> Any:
    raw_headers = {k.lower(): v for k, v in (headers or {}).items()}
    return SimpleNamespace(
        client=SimpleNamespace(host=client_host),
        headers=raw_headers,
    )


def test_local_rate_limiter_evicts_zombie_keys_and_bounds_memory() -> None:
    """本地滑动窗口限流器必须限制最大桶数并清理僵尸 Key，防止随机 IP 扫描导致内存泄漏。"""
    from app.core.rate_limit import LocalSlidingWindowRateLimiter

    limiter = LocalSlidingWindowRateLimiter(max_buckets=50)
    for idx in range(120):
        allowed, retry_after = limiter.check_and_consume(f"auth:10.0.0.{idx}", limit=5, window_seconds=60)
        assert allowed is True
        assert retry_after == 0

    assert limiter.bucket_count <= 50
    assert limiter.backend_name == "local_lru_window"


def test_extract_client_ip_respects_trusted_proxy_and_blocks_spoofing() -> None:
    """来自内网受信任 Nginx 代理时解析 X-Forwarded-For 真实 IP；来自公网直连时忽略伪造头。"""
    from app.core.rate_limit import extract_client_ip

    # 受信任 Docker/Nginx 内网代理：正确提取最左侧真实公网 IP
    trusted_req = _make_fake_request(
        "172.18.0.5",
        {"x-forwarded-for": "198.51.100.42, 172.18.0.5", "x-real-ip": "172.18.0.5"},
    )
    assert extract_client_ip(trusted_req) == "198.51.100.42"

    # 多级内网代理：回退跳过尾部受信任代理 IP，取最外层真实访客 IP
    chained_req = _make_fake_request(
        "10.0.0.2",
        {"x-forwarded-for": "203.0.113.7, 198.51.100.88, 10.0.0.2"},
    )
    assert extract_client_ip(chained_req) == "198.51.100.88"

    # 非受信任公网客户端直连并伪造 X-Forwarded-For：必须忽略伪造头
    spoof_req = _make_fake_request(
        "203.0.113.9",
        {"x-forwarded-for": "1.2.3.4", "x-real-ip": "5.6.7.8"},
    )
    assert extract_client_ip(spoof_req) == "203.0.113.9"


def test_redis_rate_limiter_enforces_shared_limit_and_graceful_degrade() -> None:
    """Redis 分布式限流器通过原子 Lua 跨实例共享配额，并在 Redis 故障时优雅降级不阻断主链路。"""
    from app.core.rate_limit import RedisSlidingWindowRateLimiter

    fake_redis = _FakeRedisForRateLimit()
    limiter_a = RedisSlidingWindowRateLimiter(fake_redis, key_prefix="test:rl:")
    limiter_b = RedisSlidingWindowRateLimiter(fake_redis, key_prefix="test:rl:")

    # 模拟两个不同 Worker 实例共享同一个配额 limit=2
    assert limiter_a.check_and_consume("auth:198.51.100.1", limit=2, window_seconds=60) == (True, 0)
    assert limiter_b.check_and_consume("auth:198.51.100.1", limit=2, window_seconds=60) == (True, 0)
    allowed, retry_after = limiter_a.check_and_consume("auth:198.51.100.1", limit=2, window_seconds=60)
    assert allowed is False
    assert retry_after >= 1
    assert limiter_a.blocked_total == 1
    assert limiter_a.backend_name == "redis_sliding_window"
    assert fake_redis.eval_calls == 3

    # Redis 故障时记录告警并降级放行（避免全站雪崩），不抛 500
    broken_limiter = RedisSlidingWindowRateLimiter(_FakeRedisForRateLimit(fail=True))
    allowed_fb, retry_fb = broken_limiter.check_and_consume("auth:198.51.100.2", limit=2, window_seconds=60)
    assert allowed_fb is True
    assert retry_fb == 0


class _FakeRedisKV:
    """内存 Redis 模拟器：支持字符串 KV、TTL、Set 索引与删除，用于跨实例 Agent 会话同步测试。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}
        self.ttls: dict[str, int] = {}

    def get(self, key: str) -> str | None:
        return self.kv.get(key)

    def setex(self, key: str, ttl: int, value: str) -> bool:
        self.kv[key] = value
        self.ttls[key] = int(ttl)
        return True

    def delete(self, *keys: str) -> int:
        cnt = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                cnt += 1
        return cnt

    def sadd(self, key: str, *members: str) -> int:
        s = self.sets.setdefault(key, set())
        before = len(s)
        s.update(members)
        return len(s) - before

    def srem(self, key: str, *members: str) -> int:
        s = self.sets.get(key)
        if not s:
            return 0
        before = len(s)
        for m in members:
            s.discard(m)
        return before - len(s)

    def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    def expire(self, key: str, ttl: int) -> bool:
        self.ttls[key] = int(ttl)
        return True


def test_session_memory_store_syncs_across_instances_via_redis() -> None:
    """多 Worker/多实例通过共享 Redis 同步 Agent 会话记忆与错题删除墓碑。"""
    from langchain_core.messages import AIMessage, HumanMessage

    from app.services.langchain_agent import SessionMemoryStore

    fake_redis = _FakeRedisKV()
    store_worker_1 = SessionMemoryStore(max_turns=8, ttl_seconds=3600, max_tokens=1600, redis_client=fake_redis)
    store_worker_2 = SessionMemoryStore(max_turns=8, ttl_seconds=3600, max_tokens=1600, redis_client=fake_redis)

    store_worker_1.append_turn(
        tenant_id="tenant_a",
        user_id=42,
        session_id="sess_shared_1",
        user_msg=HumanMessage(content="找一道高数微积分错题"),
        ai_msg=AIMessage(content="命中错题 [ID=101] 洛必达法则求极限"),
        entity_updates={
            "last_subject": "高等数学",
            "last_question_ids": [101],
            "last_question_stems": {101: "洛必达法则求极限"},
            "last_question_subjects": {101: "高等数学"},
            "last_tool": "search_wrong_questions",
        },
    )

    # Worker 2 内存为空，必须能从 Redis 还原完整历史与实体
    snap = store_worker_2.get_snapshot("tenant_a", 42, "sess_shared_1")
    assert snap["exists"] is True
    assert snap["turn_count"] == 1
    assert snap["entities"]["last_question_ids"] == [101]
    assert len(snap["history"]) == 2
    assert "洛必达法则" in snap["history"][1]["content"]

    # Worker 2 删除错题 101 后，Worker 1 读取到的会话也必须立即移除 101
    affected = store_worker_2.purge_question(user_id=42, question_id=101)
    assert affected >= 1

    snap_after = store_worker_1.get_snapshot("tenant_a", 42, "sess_shared_1")
    assert snap_after["entities"]["last_question_ids"] == []
    assert snap_after["history"] == []


def test_prometheus_metrics_endpoints_expose_standard_text_format(client: Any) -> None:
    """GET /metrics 与 GET /api/v1/metrics/prometheus 必须返回标准 Prometheus 0.0.4 文本指标。"""
    # 先触发一次健康检查确保计数 > 0
    assert client.get("/api/v1/health").status_code == 200

    for path in ("/metrics", "/api/v1/metrics/prometheus"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} failed: {resp.status_code}"
        ctype = resp.headers.get("content-type", "")
        assert "text/plain" in ctype
        assert ("version=0.0.4" in ctype) or ("version=1.0.0" in ctype)
        body = resp.text
        assert ("# TYPE ocr_http_requests_total counter" in body) or ("# TYPE ocr_http_requests counter" in body)
        assert "ocr_http_requests_total{" in body
        assert "# TYPE ocr_http_request_duration_seconds histogram" in body
        assert 'ocr_http_request_duration_seconds_bucket{le="+Inf"}' in body
        assert "ocr_http_in_flight_requests " in body
        assert "ocr_cache_hits_total " in body
        assert "ocr_rate_limit_blocked_total " in body


def test_production_secret_guard_blocks_default_weak_keys() -> None:
    """docker / production 模式下使用默认弱 JWT/文件签名密钥或默认教师邀请码必须启动熔断。"""
    from app.core.config import Settings

    # 1. docker 模式使用默认弱配置 -> 必须拒绝启动
    weak_docker = Settings(APP_MODE="docker")
    with pytest.raises(RuntimeError, match="生产安全校验失败"):
        weak_docker.validate_production_security()

    # 2. 仅换 JWT 密钥但 FILE_SIGN_SECRET_KEY 与 JWT 复用 -> 必须拒绝启动
    reused_key = "prod-very-strong-jwt-secret-key-at-least-32-chars-2026"
    same_key_cfg = Settings(
        APP_MODE="docker",
        JWT_SECRET_KEY=reused_key,
        FILE_SIGN_SECRET_KEY=reused_key,
        TEACHER_INVITE_CODE="INV-PROD-998877",
    )
    with pytest.raises(RuntimeError, match="FILE_SIGN_SECRET_KEY"):
        same_key_cfg.validate_production_security()

    # 3. 三项全部独立强配置 -> 通过校验
    strong_cfg = Settings(
        APP_MODE="docker",
        JWT_SECRET_KEY="prod-very-strong-jwt-secret-key-at-least-32-chars-2026",
        FILE_SIGN_SECRET_KEY="prod-independent-file-sign-secret-key-32-chars-9999",
        TEACHER_INVITE_CODE="INV-PROD-998877",
    )
    strong_cfg.validate_production_security()

    # 4. local 模式允许默认开发配置以便 8GB 本机零配置启动
    local_cfg = Settings(APP_MODE="local")
    local_cfg.validate_production_security()


def test_file_signature_isolated_secret_and_tenant_binding(client: Any) -> None:
    """文件签名必须使用独立密钥并绑定租户/用户，篡改参数或跨租户令牌访问均被拒绝。"""
    import hashlib
    import hmac
    import time
    from pathlib import Path
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    from app.core.config import get_settings
    from tests.conftest import ensure_test_tenant

    ensure_test_tenant("school_alpha")
    ensure_test_tenant("school_beta")

    # 租户 A 上传试卷并获取签名 URL
    reg_a = client.post(
        "/api/v1/auth/register",
        json={
            "username": "tenant_sig_a",
            "password": "pass123456",
            "role": "student",
            "tenant_id": "school_alpha",
        },
    )
    assert reg_a.status_code in (200, 409)
    login_a = client.post("/api/v1/auth/login", json={"username": "tenant_sig_a", "password": "pass123456"})
    headers_a = {"Authorization": f"Bearer {login_a.json()['data']['access_token']}"}

    # 租户 B 登录获取自身 Bearer Token
    reg_b = client.post(
        "/api/v1/auth/register",
        json={
            "username": "tenant_sig_b",
            "password": "pass123456",
            "role": "student",
            "tenant_id": "school_beta",
        },
    )
    assert reg_b.status_code in (200, 409)
    login_b = client.post("/api/v1/auth/login", json={"username": "tenant_sig_b", "password": "pass123456"})
    headers_b = {"Authorization": f"Bearer {login_b.json()['data']['access_token']}"}

    img_path = Path(__file__).resolve().parents[2] / "benchmarks" / "sample_dataset" / "01_clear_math.png"
    with img_path.open("rb") as f:
        up = client.post(
            "/api/v1/papers/upload",
            headers=headers_a,
            data={"title": "租户A私有试卷", "subject": "高等数学"},
            files={"file": ("01_clear_math.png", f, "image/png")},
        )
    assert up.status_code == 200
    signed_url = up.json()["data"]["file_url"]
    parts = urlsplit(signed_url)
    qs = dict(parse_qsl(parts.query))
    assert qs.get("tid") == "school_alpha"
    assert qs.get("uid") is not None

    # 1. 合法签名正常访问 -> 200
    assert client.get(signed_url).status_code == 200
    assert client.get(signed_url, headers=headers_a).status_code == 200

    # 2. 篡改 tid 或 uid 参数 -> 401
    tampered_qs = dict(qs)
    tampered_qs["tid"] = "school_beta"
    tampered_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(tampered_qs), ""))
    assert client.get(tampered_url).status_code == 401

    # 3. 企图用 JWT_SECRET_KEY 伪造文件签名 -> 401（密钥已独立隔离）
    settings = get_settings()
    path_tail = parts.path[len("/api/v1/files/") :]
    exp = int(time.time()) + 600
    forged_msg = f"{path_tail}:{exp}:school_alpha:{qs['uid']}".encode("utf-8")
    forged_sig = hmac.new(settings.JWT_SECRET_KEY.encode("utf-8"), forged_msg, hashlib.sha256).hexdigest()[:32]
    forged_url = f"{parts.path}?exp={exp}&tid=school_alpha&uid={qs['uid']}&sig={forged_sig}"
    assert client.get(forged_url).status_code == 401

    # 4. 租户 B 携带自身合法 Token 访问租户 A 签名 URL -> 403 跨租户拒绝
    assert client.get(signed_url, headers=headers_b).status_code == 403


def test_session_memory_cross_worker_global_op_seq_prevents_tombstone_inversion() -> None:
    """I6：多 Worker + Redis 模式下必须使用全局单调递增 op_seq，杜绝低序号 Worker 删除被高序号 Worker 复活。"""
    from langchain_core.messages import AIMessage, HumanMessage

    from app.services.langchain_agent import SessionMemoryStore

    class _SeqRedisKV(_FakeRedisKV):
        def __init__(self) -> None:
            super().__init__()
            self.counters: dict[str, int] = {}

        def incr(self, key: str) -> int:
            self.counters[key] = self.counters.get(key, 0) + 1
            return self.counters[key]

    fake_r = _SeqRedisKV()
    worker_high = SessionMemoryStore(redis_client=fake_r)
    worker_fresh = SessionMemoryStore(redis_client=fake_r)

    # 先让 worker_high 产生多次 purge，使其本地序号偏高
    for old_id in (1, 2, 3, 4, 5):
        worker_high.purge_question(user_id=99, question_id=old_id)

    # worker_high 开始执行一轮 run() 前拍下快照序号
    req_seq = worker_high.current_seq()

    # 并发地，刚启动的 worker_fresh 删除错题 777
    worker_fresh.append_turn(
        tenant_id="default",
        user_id=99,
        session_id="sess_seq",
        user_msg=HumanMessage(content="找题"),
        ai_msg=AIMessage(content="命中 [ID=777]"),
        entity_updates={"last_question_ids": [777], "last_question_stems": {777: "待删题"}},
    )
    worker_fresh.purge_question(user_id=99, question_id=777)

    # worker_high 结束并发工具调用并尝试用旧快照 req_seq 回写 777 -> 必须被全局序号墓碑拦下，不得复活
    snap = worker_high.append_turn(
        tenant_id="default",
        user_id=99,
        session_id="sess_seq",
        user_msg=HumanMessage(content="并发查询"),
        ai_msg=AIMessage(content="结果"),
        entity_updates={"last_question_ids": [777], "last_question_stems": {777: "待删题"}},
        request_seq=req_seq,
    )
    assert 777 not in snap["entities"]["last_question_ids"]


def test_prometheus_unmatched_404_routes_collapse_cardinality(client: Any) -> None:
    """I7：大量随机 404 路径不得造成 Prometheus 指标高基数爆炸，须统一归并为 /__unmatched__。"""
    for idx in range(5):
        r = client.get(f"/api/v1/nonexistent-random-probe-{idx}")
        assert r.status_code == 404

    metrics_text = client.get("/api/v1/metrics/prometheus").text
    assert 'route="/__unmatched__"' in metrics_text
    assert "nonexistent-random-probe-0" not in metrics_text



