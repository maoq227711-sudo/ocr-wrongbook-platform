"""P0 阶段安全加固与多租户真闭环 TDD 回归测试。

覆盖：
1. 教师跨租户导出 IDOR 阻断（exports.py）；
2. 统一 SSRF 防护校验器（私网 172.17~172.31、IPv6 私网/回环、DNS 解析到内网 IP、容器名、生产禁止 localhost、Agent base_url 与禁用重定向）；
3. 公开注册禁止自动建租户 & 租户级教师邀请码校验；
4. OCR 日配额（daily_ocr_quota）429 拦截与单租户在途队列上限 503 隔离；
5. 班级高频错题缓存按租户精准失效（不误清其他租户）；
6. PostgreSQL RLS SQL 策略 Fail-Closed / WITH CHECK / FORCE RLS 与非 Superuser 编排配置校验；
7. /api/v1/metrics/system 仅管理员可访问，生产环境 bypass_cache=true 仅管理员放行。
"""

from __future__ import annotations

import socket
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import hash_password
from app.core.tenant import ensure_tenant_exists
from app.infra.cache import get_cache, invalidate_user_analytics_cache
from app.infra.database import SessionLocal
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.tenant import Tenant
from app.models.user import User


def _ensure_tenant_with_code(
    tenant_id: str,
    *,
    name: str | None = None,
    teacher_invite_code: str | None = None,
    daily_ocr_quota: int = 300,
    max_active_ocr_tasks: int = 20,
    allow_public_register: bool = True,
) -> None:
    with SessionLocal() as db:
        t = ensure_tenant_exists(db, tenant_id, name=name or f"测试租户 {tenant_id}")
        if hasattr(t, "teacher_invite_code"):
            t.teacher_invite_code = teacher_invite_code
        if hasattr(t, "allow_public_register"):
            t.allow_public_register = allow_public_register
        if hasattr(t, "max_active_ocr_tasks"):
            t.max_active_ocr_tasks = max_active_ocr_tasks
        t.daily_ocr_quota = daily_ocr_quota
        t.is_active = True
        db.commit()


def _create_user_and_token(
    client: TestClient,
    username: str,
    role: str = "student",
    tenant_id: str = "default",
    password: str = "Pass123456",
) -> dict[str, str]:
    with SessionLocal() as db:
        ensure_tenant_exists(db, tenant_id)
        existing = db.query(User).filter(User.username == username).first()
        if existing is None:
            db.add(
                User(
                    username=username,
                    password_hash=hash_password(password),
                    display_name=username,
                    role=role,
                    tenant_id=tenant_id,
                )
            )
            db.commit()
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['access_token']}"}


def test_p0_teacher_cross_tenant_export_idor_blocked(client: TestClient) -> None:
    """租户 A 教师传入租户 B 学生 question_id 调用导出接口必须返回 403，同租户教师允许导出。"""
    stu_b = _create_user_and_token(client, "p0_exp_stu_b", role="student", tenant_id="p0_t_b")
    tea_a = _create_user_and_token(client, "p0_exp_tea_a", role="teacher", tenant_id="p0_t_a")
    tea_b = _create_user_and_token(client, "p0_exp_tea_b", role="teacher", tenant_id="p0_t_b")

    r_create = client.post(
        "/api/v1/questions",
        headers=stu_b,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "P0 导出跨租户隔离测试题：求 lim(x->0) sin(2x)/x",
            "answer_text": "2",
            "error_reason": "concept_unclear",
            "note_text": "机密笔记",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )
    assert r_create.status_code == 200, r_create.text
    qid = r_create.json()["data"]["question"]["id"]

    # 跨租户 A 教师导出租户 B 错题 -> 必须 403 阻断
    r_cross = client.post(
        "/api/v1/exports/paper",
        headers=tea_a,
        json={
            "title": "越权导出测试卷",
            "question_ids": [qid],
            "format": "pdf",
            "include_answer": True,
            "include_note": True,
            "include_image": False,
        },
    )
    assert r_cross.status_code == 403, f"跨租户教师竟然导出成功: {r_cross.status_code} {r_cross.text}"

    # 同租户 B 教师可正常导出
    r_same = client.post(
        "/api/v1/exports/paper",
        headers=tea_b,
        json={
            "title": "同租户讲评卷",
            "question_ids": [qid],
            "format": "pdf",
            "include_answer": True,
            "include_note": True,
            "include_image": False,
        },
    )
    assert r_same.status_code == 200, r_same.text


def test_p0_ssrf_validator_blocks_private_ipv4_ipv6_dns_and_prod_localhost() -> None:
    """公共 SSRF 校验器必须拒绝 Docker 172.17~31、IPv6 私网/回环、DNS 重绑定到私网及生产 localhost。"""
    from app.core.ssrf import validate_outbound_url

    # 拒绝 Docker 默认私网 172.17.0.2、IPv6 回环/私网、链路本地与内嵌 userinfo
    for bad_url in [
        "https://172.17.0.2/v1",
        "https://172.20.10.5/v1",
        "https://172.31.255.1/v1",
        "https://[::1]/v1",
        "https://[fc00::1]/v1",
        "https://[fe80::1]/v1",
        "https://[::ffff:127.0.0.1]/v1",
        "https://user:pass@api.openai.com/v1",
        "file:///etc/passwd",
        "http://redis:6379",
    ]:
        with pytest.raises(ValueError):
            validate_outbound_url(bad_url)

    # DNS 解析到内网 IP（172.18.0.3 / 10.0.0.5）必须拒绝
    fake_private_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.18.0.3", 443))]
    with patch("app.core.ssrf.socket.getaddrinfo", return_value=fake_private_dns):
        with pytest.raises(ValueError):
            validate_outbound_url("https://evil-rebind.example/v1")

    # DNS 解析到公网 IP 放行
    fake_public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with patch("app.core.ssrf.socket.getaddrinfo", return_value=fake_public_dns):
        assert validate_outbound_url("https://api.example.com/v1/") == "https://api.example.com/v1"

    # 生产模式必须禁止 http://127.0.0.1 与 http://localhost
    with patch("app.core.ssrf.get_settings") as mock_settings:
        mock_settings.return_value.is_production_mode = True
        with pytest.raises(ValueError):
            validate_outbound_url("http://127.0.0.1:11434/v1")
        with pytest.raises(ValueError):
            validate_outbound_url("http://localhost:11434/v1")


def test_p0_agent_orchestrator_validates_byok_base_url_against_ssrf(client: TestClient) -> None:
    """Agent 联网模式传入内网 base_url 时，必须在发起任何外部连接前被 SSRF 校验拒绝。"""
    from app.services.agent.orchestrator import wrongbook_agent

    stu = _create_user_and_token(client, "p0_agent_ssrf_stu", role="student", tenant_id="default")
    with SessionLocal() as db:
        user = db.query(User).filter(User.username == "p0_agent_ssrf_stu").first()
        assert user is not None
        with pytest.raises(ValueError):
            wrongbook_agent._run_online_llm_loop(
                query="帮我查错题",
                history=[],
                summary_text="",
                prev_entities={},
                lc_tools=[],
                tool_map={},
                api_key="fake-key",
                base_url="https://172.17.0.2:8080/v1",
                model="gpt-4o-mini",
                llm_override=None,
                max_steps=1,
            )
    assert stu["Authorization"].startswith("Bearer ")


def test_p0_register_blocks_arbitrary_tenant_creation_and_enforces_tenant_invite_code(client: TestClient) -> None:
    """公开注册严禁凭空创建新租户，且非 default 租户教师注册必须校验该租户专属邀请码。"""
    # 1. 不存在的租户直接拒绝 403，且 tenants 表不被污染
    r_ghost = client.post(
        "/api/v1/auth/register",
        json={
            "username": "p0_ghost_stu",
            "password": "Pass123456",
            "role": "student",
            "tenant_id": "p0_uncreated_school",
        },
    )
    assert r_ghost.status_code == 403, f"公开注册竟然允许新建未知租户: {r_ghost.status_code} {r_ghost.text}"
    with SessionLocal() as db:
        assert db.get(Tenant, "p0_uncreated_school") is None

    # 2. 预创建独立租户并配置租户级邀请码：全局默认口令 TEACHER-2026 不得用于该租户注册教师
    _ensure_tenant_with_code("p0_school_iso", teacher_invite_code="ISO-TEACHER-9999")
    r_bad_code = client.post(
        "/api/v1/auth/register",
        json={
            "username": "p0_iso_tea_bad",
            "password": "Pass123456",
            "role": "teacher",
            "invite_code": get_settings().TEACHER_INVITE_CODE,
            "tenant_id": "p0_school_iso",
        },
    )
    assert r_bad_code.status_code == 403, f"全局邀请码竟然跨租户生效: {r_bad_code.status_code}"

    # 携带正确租户级邀请码可注册成功
    r_ok_code = client.post(
        "/api/v1/auth/register",
        json={
            "username": "p0_iso_tea_ok",
            "password": "Pass123456",
            "role": "teacher",
            "invite_code": "ISO-TEACHER-9999",
            "tenant_id": "p0_school_iso",
        },
    )
    assert r_ok_code.status_code == 200, r_ok_code.text


def test_p0_ocr_enforces_daily_quota_and_per_tenant_queue_limit(client: TestClient) -> None:
    """ocr.py 必须真实拦截 tenants.daily_ocr_quota（429）与单租户在途任务上限（503）。"""
    _ensure_tenant_with_code("p0_quota_t", daily_ocr_quota=2, max_active_ocr_tasks=1)
    headers = _create_user_and_token(client, "p0_quota_stu", role="student", tenant_id="p0_quota_t")

    img_path = Path(__file__).resolve().parents[2] / "benchmarks" / "sample_dataset" / "01_clear_math.png"
    with img_path.open("rb") as f:
        up = client.post(
            "/api/v1/papers/upload",
            headers=headers,
            data={"title": "配额测试卷", "subject": "高等数学"},
            files={"file": ("01_clear_math.png", f, "image/png")},
        )
    assert up.status_code == 200, up.text
    paper_id = up.json()["data"]["id"]

    # 1. 一次提交 2 个选框超出单租户在途队列上限 max_active_ocr_tasks=1 -> 必须 503
    r_queue = client.post(
        "/api/v1/ocr/submit",
        headers=headers,
        json={
            "paper_id": paper_id,
            "page_no": 1,
            "boxes": [
                {"x": 0.05, "y": 0.05, "w": 0.4, "h": 0.3},
                {"x": 0.05, "y": 0.45, "w": 0.4, "h": 0.3},
            ],
            "auto_split_if_fullpage": False,
        },
    )
    assert r_queue.status_code == 503, f"单租户在途队列上限未拦截: {r_queue.status_code} {r_queue.text}"

    # 2. 放宽在途队列上限，但插入 2 条今日已完成任务占满 daily_ocr_quota=2 -> 再提交必须 429
    with SessionLocal() as db:
        t = db.get(Tenant, "p0_quota_t")
        assert t is not None
        t.max_active_ocr_tasks = 10
        user = db.query(User).filter(User.username == "p0_quota_stu").first()
        paper = db.get(ExamPaper, paper_id)
        assert user is not None and paper is not None
        for _ in range(2):
            db.add(
                OcrTask(
                    user_id=user.id,
                    paper_id=paper.id,
                    page_no=1,
                    crop_box_json={"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.5},
                    preprocess_options_json={},
                    formula_enabled=False,
                    status="SUCCESS",
                )
            )
        db.commit()

    r_quota = client.post(
        "/api/v1/ocr/submit",
        headers=headers,
        json={
            "paper_id": paper_id,
            "page_no": 1,
            "boxes": [{"x": 0.05, "y": 0.05, "w": 0.4, "h": 0.3}],
            "auto_split_if_fullpage": False,
        },
    )
    assert r_quota.status_code == 429, f"租户 daily_ocr_quota 未拦截: {r_quota.status_code} {r_quota.text}"


def test_p0_analytics_cache_invalidation_is_tenant_scoped() -> None:
    """租户 A 错题变更触发缓存失效时，不得清除租户 B 的 analytics:class_top 缓存。"""
    cache = get_cache()
    key_a = "analytics:class_top:tenant_alpha:ALL:20"
    key_b = "analytics:class_top:tenant_beta:ALL:20"
    key_global = "analytics:class_top:GLOBAL:ALL:20"
    cache.set_json(key_a, {"items": ["a"]}, ttl_seconds=120)
    cache.set_json(key_b, {"items": ["b"]}, ttl_seconds=120)
    cache.set_json(key_global, {"items": ["g"]}, ttl_seconds=120)

    invalidate_user_analytics_cache(user_id=999, tenant_id="tenant_alpha")

    assert cache.get_json(key_a) is None
    assert cache.get_json(key_global) is None
    assert cache.get_json(key_b) == {"items": ["b"]}


def test_p0_metrics_system_admin_only_and_prod_bypass_cache_guard(client: TestClient) -> None:
    """/api/v1/metrics/system 仅管理员可见；生产环境 bypass_cache=true 仅对管理员开放。"""
    stu = _create_user_and_token(client, "p0_met_stu", role="student", tenant_id="default")
    tea = _create_user_and_token(client, "p0_met_tea", role="teacher", tenant_id="default")
    adm = _create_user_and_token(client, "p0_met_adm", role="admin", tenant_id="default")

    assert client.get("/api/v1/metrics/system", headers=stu).status_code == 403
    assert client.get("/api/v1/metrics/system", headers=tea).status_code == 403
    assert client.get("/api/v1/metrics/system", headers=adm).status_code == 200

    # 普通登录用户可通过轻量 /api/v1/metrics/quota 获取本人租户配额，不泄露全局 traces
    r_q = client.get("/api/v1/metrics/quota", headers=stu)
    assert r_q.status_code == 200
    assert "tenant_id" in r_q.json()["data"]
    assert "recent_traces" not in r_q.json()["data"]

    # 生产模式下学生/教师传 bypass_cache=true 必须返回 403，管理员放行
    with patch("app.api.v1.analytics.get_settings") as mock_s:
        mock_s.return_value.is_production_mode = True
        assert client.get("/api/v1/analytics/overview?bypass_cache=true", headers=stu).status_code == 403
        assert client.get("/api/v1/analytics/class-top-errors?bypass_cache=true", headers=tea).status_code == 403
        assert client.get("/api/v1/analytics/overview?bypass_cache=true", headers=adm).status_code == 200


def test_p0_postgres_rls_fail_closed_and_non_superuser_compose() -> None:
    """postgres_rls.sql 不得包含业务表空值 Fail-Open 条件，且须含 WITH CHECK、FORCE RLS 与非 Superuser 应用角色。"""
    root = Path(__file__).resolve().parents[2]
    rls_sql = (root / "deploy" / "postgres_rls.sql").read_text(encoding="utf-8")
    compose_yml = (root / "docker-compose.yml").read_text(encoding="utf-8")
    init_role_sql = root / "deploy" / "postgres_init_app_role.sql"

    assert "COALESCE(current_setting('app.current_tenant_id', true), '') = ''" not in rls_sql
    assert rls_sql.count("FORCE ROW LEVEL SECURITY") >= 5
    assert rls_sql.count("WITH CHECK") >= 5
    assert init_role_sql.is_file()
    role_text = init_role_sql.read_text(encoding="utf-8")
    assert "NOSUPERUSER" in role_text.upper()
    assert "NOBYPASSRLS" in role_text.upper()
    assert "POSTGRES_APP_USER" in compose_yml
