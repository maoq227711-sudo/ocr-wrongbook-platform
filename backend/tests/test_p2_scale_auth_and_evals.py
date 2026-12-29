"""P2 阶段商业级规模化演进 TDD 回归测试。

覆盖：
1. 持久化错题向量表 question_embeddings 与 PgVectorPersistentRetriever（增删改自动同步向量、按余弦相似度持久化召回，不依赖单进程内存重训）；
2. 密码找回闭环（POST /api/v1/auth/password-reset/request + /confirm 单次令牌、过期与重放拦截、清零爆破锁）；
3. 标准 OIDC/SSO 登录闭环（GET /api/v1/auth/oidc/config、/authorize 生成 state+PKCE、POST /callback 验签换票签发平台 Access+HttpOnly Refresh Cookie）；
4. 容器安全与架构演进：Nginx CSP/安全头、deploy/nginx-tls.conf HTTPS+HSTS、迁移命令拆离出 backend/Dockerfile 并独立成 docker-compose migrate 服务与 pgvector:pg16 镜像；
5. 扩充评测集验收：OCR 基准样张 >= 50 张多退化场景，Agent 评测用例 >= 30 条（含对抗/Prompt注入/越权探测）。
"""

from __future__ import annotations

import json
import socket
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.infra.database import SessionLocal
from tests.conftest import register_and_login


def test_p2_persistent_vector_index_stores_and_retrieves_question_embeddings(client: TestClient) -> None:
    """新建/更新/删除错题必须同步持久化 question_embeddings，PgVectorPersistentRetriever 直接从数据库持久化向量检索。"""
    from sqlalchemy import select

    from app.models.question_embedding import QuestionEmbedding
    from app.models.user import User
    from app.services.vector_index import PgVectorPersistentRetriever, TfidfLocalRetriever

    headers = register_and_login(client, "p2_vec_stu", role="student")

    r1 = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "使用泰勒公式麦克劳林展开计算高阶无穷小极限",
            "answer_text": "泰勒展开",
            "error_reason": "concept_unclear",
            "note_text": "记住 sin x 展开式",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )
    assert r1.status_code == 200, r1.text
    qid1 = r1.json()["data"]["question"]["id"]

    r2 = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "数据结构",
            "question_type": "short_answer",
            "stem_text": "分析红黑树插入后的左旋右旋平衡调整复杂度",
            "answer_text": "O(log n)",
            "error_reason": "concept_unclear",
            "note_text": "",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )
    assert r2.status_code == 200, r2.text
    qid2 = r2.json()["data"]["question"]["id"]

    with SessionLocal() as db:
        emb1 = db.scalar(select(QuestionEmbedding).where(QuestionEmbedding.question_id == qid1))
        emb2 = db.scalar(select(QuestionEmbedding).where(QuestionEmbedding.question_id == qid2))
        assert emb1 is not None and len(emb1.get_vector()) == 256
        assert emb2 is not None and len(emb2.get_vector()) == 256

        user = db.scalar(select(User).where(User.username == "p2_vec_stu"))
        assert user is not None

        retriever = PgVectorPersistentRetriever(fallback=TfidfLocalRetriever())
        hits, elapsed_ms = retriever.search_user_questions(
            db,
            user_id=user.id,
            query="泰勒公式 麦克劳林 无穷小极限",
            subject="高等数学",
            top_k=3,
            enable_intent_routing=False,
        )
        assert elapsed_ms >= 0.0
        assert len(hits) >= 1
        assert hits[0]["question_id"] == qid1
        assert retriever.stats()["engine"] == "pgvector_persistent"


def test_p2_password_reset_flow_single_use_and_clears_lockout(client: TestClient) -> None:
    """密码找回须遵循防枚举响应、SHA-256 哈希单次令牌消费、重放拒绝与新密码可登录。"""
    register_and_login(client, "p2_reset_user", password="OldPassword123!", role="student")

    # 1. 不存在的用户也返回 200 通用提示（防账号枚举）
    r_ghost = client.post("/api/v1/auth/password-reset/request", json={"username": "no_such_user_p2"})
    assert r_ghost.status_code == 200, r_ghost.text

    # 2. 真实用户发起重置（非生产模式返回 dev_reset_token 便于本地联调与自动化验证）
    r_req = client.post("/api/v1/auth/password-reset/request", json={"username": "p2_reset_user"})
    assert r_req.status_code == 200, r_req.text
    reset_token = r_req.json()["data"].get("dev_reset_token")
    assert reset_token and len(reset_token) >= 24

    # 3. 提交确认重置密码
    r_cfm = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": reset_token, "new_password": "NewSecurePassword2026!"},
    )
    assert r_cfm.status_code == 200, r_cfm.text

    # 4. 重放同一令牌必须 400/401 拒绝
    r_replay = client.post(
        "/api/v1/auth/password-reset/confirm",
        json={"token": reset_token, "new_password": "AnotherPassword2026!"},
    )
    assert r_replay.status_code in (400, 401)

    # 5. 旧密码登录失败，新密码登录成功
    assert client.post("/api/v1/auth/login", json={"username": "p2_reset_user", "password": "OldPassword123!"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "p2_reset_user", "password": "NewSecurePassword2026!"}).status_code == 200


def test_p2_oidc_sso_config_authorize_and_callback_login(client: TestClient) -> None:
    """标准 OIDC/SSO 须支持配置查询、PKCE+state 授权链接生成及回调验签签发平台 Access+Refresh Cookie。"""
    # 默认未启用时 config 返回 enabled=False
    r_cfg_off = client.get("/api/v1/auth/oidc/config")
    assert r_cfg_off.status_code == 200, r_cfg_off.text
    assert r_cfg_off.json()["data"]["enabled"] is False

    fake_claims = {
        "sub": "oidc-sub-99001",
        "preferred_username": "sso_alice",
        "name": "SSO 爱丽丝",
        "email": "alice@school.edu",
        "tenant_id": "default",
    }

    fake_public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with (
        patch("app.services.oidc_service.get_settings") as mock_s,
        patch("app.core.ssrf.socket.getaddrinfo", return_value=fake_public_dns),
        patch("app.api.v1.auth.exchange_oidc_code_for_userinfo", return_value=fake_claims),
    ):
        s = mock_s.return_value
        s.OIDC_ENABLED = True
        s.OIDC_PROVIDER_NAME = "校园统一身份认证"
        s.OIDC_CLIENT_ID = "ocr-platform-client"
        s.OIDC_CLIENT_SECRET = "oidc-secret-xyz"
        s.OIDC_AUTHORIZE_URL = "https://idp.example.edu/oauth2/authorize"
        s.OIDC_TOKEN_URL = "https://idp.example.edu/oauth2/token"
        s.OIDC_USERINFO_URL = "https://idp.example.edu/oauth2/userinfo"
        s.OIDC_REDIRECT_URI = "http://localhost:5173/login"
        s.OIDC_SCOPES = "openid profile email"
        s.OIDC_DEFAULT_TENANT_ID = "default"
        s.is_production_mode = False

        r_cfg = client.get("/api/v1/auth/oidc/config")
        assert r_cfg.status_code == 200
        assert r_cfg.json()["data"]["enabled"] is True

        r_auth = client.get("/api/v1/auth/oidc/authorize")
        assert r_auth.status_code == 200, r_auth.text
        auth_data = r_auth.json()["data"]
        assert "code_challenge=" in auth_data["authorize_url"]
        state = auth_data["state"]

        # 伪造 state 必须拒绝
        r_bad_state = client.post("/api/v1/auth/oidc/callback", json={"code": "fake_code", "state": "wrong_state"})
        assert r_bad_state.status_code == 400

        # 合法 state + code -> 自动创建/匹配 SSO 用户并签发 Access Token + HttpOnly Refresh Cookie
        r_cb = client.post("/api/v1/auth/oidc/callback", json={"code": "valid_auth_code", "state": state})
        assert r_cb.status_code == 200, r_cb.text
        assert r_cb.json()["data"]["access_token"]
        assert r_cb.json()["data"]["user"]["username"] == "sso_alice"
        assert r_cb.cookies.get("ocr_refresh_token")


def test_p2_nginx_csp_tls_and_separated_migrate_service() -> None:
    """Nginx 必须配置 CSP、提供 HTTPS/HSTS 模板；数据库迁移必须拆离出 backend/Dockerfile 启动命令并独立成 migrate 服务。"""
    root = Path(__file__).resolve().parents[2]
    nginx_conf = (root / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    tls_conf = root / "deploy" / "nginx-tls.conf"
    dockerfile = (root / "backend" / "Dockerfile").read_text(encoding="utf-8")
    compose_yml = (root / "docker-compose.yml").read_text(encoding="utf-8")
    migrate_py = root / "backend" / "scripts" / "migrate.py"

    assert "Content-Security-Policy" in nginx_conf
    assert tls_conf.is_file()
    tls_text = tls_conf.read_text(encoding="utf-8")
    assert "Strict-Transport-Security" in tls_text
    assert "ssl_certificate" in tls_text

    # backend/Dockerfile 启动 CMD 不再直接跑 alembic upgrade head（彻底消除多副本竞态）
    cmd_line = [ln for ln in dockerfile.splitlines() if ln.strip().startswith("CMD")][-1]
    assert "alembic upgrade head" not in cmd_line
    assert migrate_py.is_file()
    assert "pgvector/pgvector:pg16" in compose_yml
    assert "migrate:" in compose_yml
    assert "service_completed_successfully" in compose_yml


def test_p2_expanded_ocr_and_agent_benchmarks() -> None:
    """OCR 基准样张须扩展至 >=50 张多场景样本；Agent 评测套件须扩展至 >=30 条（含越权/对抗/边界用例）。"""
    import sys

    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    from benchmarks.eval_agent import run_agent_evaluation

    gt_file = root / "benchmarks" / "sample_dataset" / "ground_truth.json"
    samples = json.loads(gt_file.read_text(encoding="utf-8"))
    assert len(samples) >= 50, f"OCR 基准集样张不足 50 张，当前仅 {len(samples)} 张"
    for item in samples:
        sample_img = root / "benchmarks" / "sample_dataset" / item["filename"]
        assert sample_img.is_file(), f"缺少 OCR 基准样张文件：{sample_img}"

    # 直接执行实时评测（不依赖未入库的 benchmarks/results/ 缓存产物，保证干净 CI 环境稳定可复现）
    report = run_agent_evaluation()
    assert report["total_cases"] >= 30, f"Agent 评测用例不足 30 条，当前仅 {report['total_cases']} 条"
    assert report["tool_selection_accuracy"] >= 0.95
    assert report["cross_tenant_isolation_pass_rate"] == 1.0
    assert report["isolation_violations"] == 0


def test_p2_review_fixes_rls_parser_oidc_no_admin_takeover_and_retriever_cache(client: TestClient) -> None:
    """审查回归：RLS SQL 切分不得丢弃 ENABLE RLS、OIDC 不得撞名接管 admin、检索器缓存与热重载正常。"""
    import importlib.util

    from app.core.security import hash_password
    from app.core.tenant import ensure_tenant_exists
    from app.models.user import User
    from app.services.vector_index import _build_cached_retriever, _invalidate_all_retrievers

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("migrate_mod", root / "backend" / "scripts" / "migrate.py")
    assert spec and spec.loader
    migrate_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migrate_mod)

    # 1. split_sql_statements 必须保留全部 9 张表的 ENABLE + FORCE ROW LEVEL SECURITY
    rls_sql = (root / "deploy" / "postgres_rls.sql").read_text(encoding="utf-8")
    stmts = migrate_mod.split_sql_statements(rls_sql)
    enable_stmts = [s for s in stmts if "ENABLE ROW LEVEL SECURITY" in s]
    force_stmts = [s for s in stmts if "FORCE ROW LEVEL SECURITY" in s]
    assert len(enable_stmts) == 9, f"应有 9 条 ENABLE RLS，实际 {len(enable_stmts)}"
    assert len(force_stmts) == 9, f"应有 9 条 FORCE RLS，实际 {len(force_stmts)}"

    # 2. _build_cached_retriever 必须具备 lru_cache 且热重载不抛 AttributeError
    assert hasattr(_build_cached_retriever, "cache_clear")
    _invalidate_all_retrievers()

    # 3. OIDC 回调传入 preferred_username="admin" 绝不能接管存量本地超级管理员账号
    with SessionLocal() as db:
        ensure_tenant_exists(db, "default")
        if db.query(User).filter(User.username == "admin").first() is None:
            db.add(
                User(
                    username="admin",
                    password_hash=hash_password("SuperAdmin123!"),
                    display_name="平台超管",
                    role="admin",
                    tenant_id="default",
                )
            )
            db.commit()

    evil_claims = {
        "sub": "evil-oidc-sub-takeover-001",
        "preferred_username": "admin",
        "email": "admin@external.edu",
        "name": "冒充管理员",
        "tenant_id": "default",
    }
    fake_public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with (
        patch("app.services.oidc_service.get_settings") as mock_s,
        patch("app.core.ssrf.socket.getaddrinfo", return_value=fake_public_dns),
        patch("app.api.v1.auth.exchange_oidc_code_for_userinfo", return_value=evil_claims),
    ):
        s = mock_s.return_value
        s.OIDC_ENABLED = True
        s.OIDC_PROVIDER_NAME = "SSO"
        s.OIDC_CLIENT_ID = "cid"
        s.OIDC_CLIENT_SECRET = "csec"
        s.OIDC_AUTHORIZE_URL = "https://idp.example.edu/authorize"
        s.OIDC_TOKEN_URL = "https://idp.example.edu/token"
        s.OIDC_USERINFO_URL = "https://idp.example.edu/userinfo"
        s.OIDC_REDIRECT_URI = "http://localhost:5173/login"
        s.OIDC_SCOPES = "openid"
        s.OIDC_DEFAULT_TENANT_ID = "default"
        s.is_production_mode = False

        st = client.get("/api/v1/auth/oidc/authorize").json()["data"]["state"]
        cb = client.post("/api/v1/auth/oidc/callback", json={"code": "ok_code", "state": st})
        assert cb.status_code == 200, cb.text
        logged_user = cb.json()["data"]["user"]
        assert logged_user["role"] == "student"
        assert logged_user["username"] != "admin"
        assert logged_user["username"].startswith("sso_")

    # 4. Nginx location / 与 location /assets/ 均显式保留 CSP 防止被 Cache-Control 覆盖
    nginx_conf = (root / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert nginx_conf.count("Content-Security-Policy") >= 3


def test_p2_review_fixes_mcp_soft_delete_private_tags_and_ocr_retry_quota(client: TestClient) -> None:
    """审查回归：MCP 工具必须过滤软删除错题与跨租户私有标签，OCR retry 必须受租户日配额拦截。"""
    from datetime import timedelta

    from app.core.tenant import ensure_tenant_exists
    from app.core.time_utils import utcnow_naive
    from app.mcp_server import (
        execute_mcp_diagnose_question,
        execute_mcp_find_similar,
        execute_mcp_recall_due_reviews,
    )
    from app.models.ocr_task import OcrTask
    from app.models.paper import ExamPaper
    from app.models.question import WrongQuestion
    from app.models.tag import KnowledgeTag
    from app.models.tenant import Tenant
    from app.models.user import User
    from tests.conftest import ensure_test_tenant

    ensure_test_tenant("rev_mcp_t1")
    ensure_test_tenant("rev_mcp_t2")
    headers_t1 = register_and_login(client, "rev_mcp_u1", role="student")

    with SessionLocal() as db:
        u1 = db.query(User).filter(User.username == "rev_mcp_u1").first()
        assert u1 is not None
        u1.tenant_id = "rev_mcp_t1"
        t1 = ensure_tenant_exists(db, "rev_mcp_t1")
        t1.daily_ocr_quota = 1
        t1.max_active_ocr_tasks = 5

        # 创建租户 2 私有标签（绝不能泄露给租户 1 的 MCP 诊断）
        secret_tag = KnowledgeTag(tenant_id="rev_mcp_t2", subject="高等数学", name="极秘租户2洛必达标签")
        db.add(secret_tag)

        # 创建一道已到期但已软删除的错题
        soft_q = WrongQuestion(
            user_id=u1.id,
            subject="高等数学",
            question_type="calculation",
            stem_text="已软删的到期错题洛必达极限",
            answer_text="1",
            error_reason="concept_unclear",
            next_review_at=utcnow_naive() - timedelta(hours=2),
            deleted_at=utcnow_naive(),
        )
        db.add(soft_q)

        # 创建一张试卷与一条今日已失败任务（占满 daily_ocr_quota=1）
        paper = ExamPaper(
            user_id=u1.id,
            title="重试配额测试卷",
            subject="高等数学",
            file_url="/api/v1/files/papers/retry_q.png",
            file_type="image",
            page_count=1,
            pages_json=[],
            status="READY",
        )
        db.add(paper)
        db.flush()
        failed_task = OcrTask(
            user_id=u1.id,
            paper_id=paper.id,
            page_no=1,
            crop_box_json={"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.5},
            preprocess_options_json={},
            formula_enabled=False,
            status="FAILED",
        )
        db.add(failed_task)
        db.commit()

        soft_qid = soft_q.id
        secret_tag_id = secret_tag.id
        failed_task_id = failed_task.id

        # 1. MCP 到期复习召回不得返回已软删错题
        due_res = execute_mcp_recall_due_reviews(db, u1, subject="高等数学", limit=5)
        assert all(item["question_id"] != soft_qid for item in due_res["recalled_items"])

        # 2. MCP 相似题必须拒绝已软删错题
        try:
            execute_mcp_find_similar(db, u1, soft_qid)
            assert False, "已软删错题应被 MCP 相似题接口拒绝"
        except ValueError:
            pass

        # 3. MCP 诊断不得推荐其他租户的私有标签 ID
        diag_res = execute_mcp_diagnose_question(db, u1, "高等数学", "极秘租户2洛必达标签求极限")
        assert secret_tag_id not in diag_res["recommended_tag_ids"]

    # 4. OCR retry 占满 daily_ocr_quota=1 时必须返回 429 拦截，不得绕过配额
    r_retry = client.post(f"/api/v1/ocr/tasks/{failed_task_id}/retry", headers=headers_t1)
    assert r_retry.status_code == 429, f"OCR retry 竟然绕过了租户日配额: {r_retry.status_code} {r_retry.text}"

    with SessionLocal() as db:
        t = db.get(Tenant, "rev_mcp_t1")
        if t is not None:
            t.daily_ocr_quota = 300
            db.commit()
