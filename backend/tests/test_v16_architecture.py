"""v1.6.0 架构升级测试：独立租户实体表与强隔离、113 类规则外置 JSON、可插拔检索抽象与后端 Agent 子包拆分。"""

from typing import Any

from fastapi.testclient import TestClient


def test_tenant_entity_table_foreign_key_dynamic_quota_and_disable_guard(client: TestClient) -> None:
    """独立 tenants 表必须真实存在、支持动态配额，并在租户禁用时全链路拦截注册/登录/续期/受保护接口。"""
    from sqlalchemy import inspect as sa_inspect, select

    from app.core.tenant import apply_tenant_user_scope, check_paper_quota, ensure_tenant_exists, get_tenant_quota_snapshot
    from app.infra.database import SessionLocal, engine
    from app.models.paper import ExamPaper
    from app.models.tenant import Tenant
    from app.models.user import User

    # 1. tenants 表与 users.tenant_id 外键必须真实存在
    inspector = sa_inspect(engine)
    assert "tenants" in inspector.get_table_names()
    fks = inspector.get_foreign_keys("users")
    assert any(fk.get("referred_table") == "tenants" and "tenant_id" in (fk.get("constrained_columns") or []) for fk in fks)

    from tests.conftest import ensure_test_tenant

    # 2. 预建独立租户后注册用户 -> 支持自定义动态配额
    ensure_test_tenant("campus_x")
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "username": "v16_tenant_u1",
            "password": "pass123456",
            "role": "student",
            "tenant_id": "campus_x",
        },
    )
    assert reg.status_code in (200, 409)
    login = client.post("/api/v1/auth/login", json={"username": "v16_tenant_u1", "password": "pass123456"})
    assert login.status_code == 200
    token = login.json()["data"]["access_token"]
    refresh_cookie = login.cookies.get("ocr_refresh_token")
    assert refresh_cookie

    with SessionLocal() as db:
        tenant = ensure_tenant_exists(db, "campus_x", name="X 校区")
        assert isinstance(tenant, Tenant)
        assert tenant.id == "campus_x"
        tenant.max_papers_per_user = 1
        tenant.daily_ocr_quota = 50
        db.commit()

        user = db.scalar(select(User).where(User.username == "v16_tenant_u1"))
        assert user is not None
        snap = get_tenant_quota_snapshot(db, user)
        assert snap["isolation_mode"] == "tenant_entity_fk_rbac"
        assert snap["papers_quota"] == 1
        assert snap["daily_ocr_quota"] == 50

        # 插入 1 份试卷后，再调用 check_paper_quota 必须触发动态配额 429 拦截
        db.add(
            ExamPaper(
                user_id=user.id,
                title="配额测试卷",
                subject="高等数学",
                file_url="/api/v1/files/papers/quota_demo.png",
                file_type="image",
                page_count=1,
                pages_json=[],
                status="READY",
            )
        )
        db.commit()
        from app.core.response import BusinessException
        import pytest

        with pytest.raises(BusinessException) as exc_info:
            check_paper_quota(db, user)
        assert exc_info.value.http_status == 429

        # 验证 apply_tenant_user_scope 严格过滤跨租户用户
        scoped = list(db.scalars(apply_tenant_user_scope(select(User), User, user)).all())
        assert all(u.tenant_id == "campus_x" for u in scoped)

        # 3. 禁用该租户 -> 已有令牌 /me、/refresh、登录与同租户新注册全部返回 403
        tenant.is_active = False
        db.commit()

    try:
        assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 403
        assert client.post("/api/v1/auth/refresh", cookies={"ocr_refresh_token": refresh_cookie}).status_code == 403
        assert client.post("/api/v1/auth/login", json={"username": "v16_tenant_u1", "password": "pass123456"}).status_code == 403
        assert (
            client.post(
                "/api/v1/auth/register",
                json={"username": "v16_tenant_u2", "password": "pass123456", "role": "student", "tenant_id": "campus_x"},
            ).status_code
            == 403
        )
    finally:
        with SessionLocal() as db:
            t = db.get(Tenant, "campus_x")
            if t is not None:
                t.is_active = True
                db.commit()


def test_knowledge_rules_externalized_to_json_with_schema_validation(tmp_path: Any) -> None:
    """113 类知识规则必须外置为结构化 JSON 资产并通过严格 Schema 与唯一性校验加载。"""
    import json
    from pathlib import Path

    import pytest

    from app.services.knowledge_rules import (
        DEFAULT_RULES_JSON_PATH,
        OFFLINE_KNOWLEDGE_RULES,
        get_covered_subjects,
        load_knowledge_rules,
    )

    assert DEFAULT_RULES_JSON_PATH.is_file()
    raw = json.loads(DEFAULT_RULES_JSON_PATH.read_text(encoding="utf-8"))
    assert raw["rule_count"] == 113
    assert len(raw["rules"]) == 113
    assert len(OFFLINE_KNOWLEDGE_RULES) == 113
    assert len(get_covered_subjects()) == 8

    # 验证重复 rule_id 或缺字段的损坏 JSON 必须被拒绝
    bad_dup = Path(tmp_path) / "dup.json"
    bad_dup.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "rules": [raw["rules"][0], raw["rules"][0]],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="重复"):
        load_knowledge_rules(bad_dup)

    bad_missing = Path(tmp_path) / "missing.json"
    bad_missing.write_text(json.dumps({"schema_version": "1.0", "rules": [{"rule_id": "x"}]}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_knowledge_rules(bad_missing)


def test_pluggable_embedding_retriever_semantic_recall_and_graceful_fallback() -> None:
    """可插拔稠密 Embedding 检索器支持零字面重合语义召回，并在异常时无缝回退至 TF-IDF 检索器。"""
    from app.services.vector_index import (
        BaseVectorRetriever,
        OpenAICompatibleEmbeddingRetriever,
        TfidfLocalRetriever,
        get_retriever,
    )

    base = TfidfLocalRetriever()
    assert isinstance(base, BaseVectorRetriever)
    assert isinstance(get_retriever(), BaseVectorRetriever)

    # 模拟稠密语义向量器：让“零比零型求导消元”与“洛必达”在向量空间方向完全一致（即使零字面重合）
    def fake_embed(texts: list[str]) -> list[list[float]]:
        vecs: list[list[float]] = []
        for t in texts:
            if "洛必达" in t or "零比零型分子分母分别微分" in t:
                vecs.append([1.0, 0.0, 0.0])
            elif "红黑树" in t:
                vecs.append([0.0, 1.0, 0.0])
            else:
                vecs.append([0.0, 0.0, 1.0])
        return vecs

    dense = OpenAICompatibleEmbeddingRetriever(
        fallback=base,
        api_base="https://example.invalid/v1",
        api_key="test-key",
        model="text-embedding-3-small",
        embed_fn=fake_embed,
    )
    hits, elapsed = dense.search_knowledge_rules(query="零比零型分子分母分别微分", subject="高等数学", top_k=3)
    assert elapsed >= 0.0
    assert len(hits) >= 1
    assert any("极限" in h["title"] or "洛必达" in str(h["knowledge"]) for h in hits)
    assert dense.stats()["engine"] == "openai_compatible_embedding"

    # 模拟外部 Embedding API 故障 -> 自动回退至 TF-IDF 不抛异常
    def failing_embed(_texts: list[str]) -> list[list[float]]:
        raise RuntimeError("embedding upstream timeout")

    degraded = OpenAICompatibleEmbeddingRetriever(
        fallback=base,
        api_base="https://example.invalid/v1",
        api_key="test-key",
        model="text-embedding-3-small",
        embed_fn=failing_embed,
    )
    fb_hits, _ = degraded.search_knowledge_rules(query="对称区间定积分奇偶性", subject="高等数学", top_k=3)
    assert len(fb_hits) >= 1
    assert degraded.stats()["fallback_count"] >= 1


def test_agent_modular_subpackage_splits_god_file_and_preserves_singletons() -> None:
    """langchain_agent.py 必须拆分为 5 模块子包，原门面 < 150 行且与子包共享完全一致的全局单例。"""
    from pathlib import Path

    from app.services import agent as agent_pkg
    from app.services import langchain_agent as legacy_facade
    from app.services.agent import intent, memory, orchestrator, registry, renderer

    assert hasattr(registry, "AgentToolRegistry")
    assert hasattr(memory, "SessionMemoryStore")
    assert hasattr(intent, "_plan_offline_tool_call")
    assert hasattr(renderer, "_hydrate_question_cards")
    assert hasattr(orchestrator, "WrongbookLangChainAgent")

    # 门面与子包必须共享完全相同的全局单例对象（防状态割裂）
    assert agent_pkg.agent_tool_registry is legacy_facade.agent_tool_registry
    assert agent_pkg.agent_memory_store is legacy_facade.agent_memory_store
    assert agent_pkg.wrongbook_agent is legacy_facade.wrongbook_agent

    # 门面文件本身已瘦身至 150 行以内
    facade_lines = Path(legacy_facade.__file__).read_text(encoding="utf-8").splitlines()
    assert len(facade_lines) < 150


def test_review_fixes_retriever_contract_disabled_tenant_files_and_hot_reload(client: TestClient, tmp_path: Any) -> None:
    """C1, C2, I3, I4：检索器返回契约严格一致、停用租户拦截文件访问、热重载联动清理索引、dirty 租户变更自动补建。"""
    import json
    from pathlib import Path

    from sqlalchemy import select

    from app.infra.database import SessionLocal
    from app.models.tenant import Tenant
    from app.models.user import User
    from app.services.knowledge_rules import DEFAULT_RULES_JSON_PATH, reload_knowledge_rules
    from app.services.vector_index import (
        OpenAICompatibleEmbeddingRetriever,
        TfidfLocalRetriever,
        local_vector_index,
    )

    # 1. C1：TfidfLocalRetriever 与 OpenAICompatibleEmbeddingRetriever 返回字段契约必须完全一致
    base = TfidfLocalRetriever()
    dense = OpenAICompatibleEmbeddingRetriever(
        fallback=base,
        api_base="https://example.invalid/v1",
        api_key="test-key",
        model="text-embedding-3-small",
        embed_fn=lambda texts: [[1.0, 0.0] if ("定积分" in t or "对称区间" in t) else [0.0, 1.0] for t in texts],
    )
    tfidf_hits, _ = base.search_knowledge_rules("对称区间定积分奇偶性", subject="高等数学", top_k=2)
    dense_hits, _ = dense.search_knowledge_rules("对称区间定积分奇偶性", subject="高等数学", top_k=2)
    assert tfidf_hits and dense_hits
    assert set(tfidf_hits[0].keys()) == set(dense_hits[0].keys())
    assert "best_method" in dense_hits[0] and "knowledge" in dense_hits[0]
    assert hasattr(dense, "is_pure_browse_query")

    # 2. C2：停用租户后，无论带 Token 还是仅凭签名访问 /api/v1/files/... 均返回 403
    from tests.conftest import ensure_test_tenant

    ensure_test_tenant("campus_file_off")
    reg = client.post(
        "/api/v1/auth/register",
        json={"username": "v16_file_dis_u", "password": "pass123456", "role": "student", "tenant_id": "campus_file_off"},
    )
    assert reg.status_code in (200, 409)
    login = client.post("/api/v1/auth/login", json={"username": "v16_file_dis_u", "password": "pass123456"})
    headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
    img_path = Path(__file__).resolve().parents[2] / "benchmarks" / "sample_dataset" / "01_clear_math.png"
    with img_path.open("rb") as f:
        up = client.post(
            "/api/v1/papers/upload",
            headers=headers,
            data={"title": "停用租户文件测试", "subject": "高等数学"},
            files={"file": ("01_clear_math.png", f, "image/png")},
        )
    assert up.status_code == 200
    signed_url = up.json()["data"]["file_url"]
    assert client.get(signed_url).status_code == 200

    with SessionLocal() as db:
        t = db.get(Tenant, "campus_file_off")
        assert t is not None
        t.is_active = False
        db.commit()

    try:
        assert client.get(signed_url).status_code == 403
        assert client.get(signed_url, headers=headers).status_code == 403
    finally:
        with SessionLocal() as db:
            t = db.get(Tenant, "campus_file_off")
            if t is not None:
                t.is_active = True
                db.commit()

    # 3. I4：修改已存在用户 tenant_id（session.dirty）时自动补建新租户满足外键
    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.username == "v16_file_dis_u"))
        assert u is not None
        u.tenant_id = "campus_dirty_migrated"
        db.commit()
        assert db.get(Tenant, "campus_dirty_migrated") is not None

    # 4. I3：reload_knowledge_rules 必须联动清理向量索引缓存
    raw = json.loads(DEFAULT_RULES_JSON_PATH.read_text(encoding="utf-8"))
    subset_path = Path(tmp_path) / "subset_rules.json"
    subset_path.write_text(
        json.dumps({"schema_version": "1.0", "rules": raw["rules"][:5]}, ensure_ascii=False),
        encoding="utf-8",
    )
    try:
        reload_knowledge_rules(subset_path)
        assert local_vector_index.stats()["indexed_kb_docs"] == 5
    finally:
        reload_knowledge_rules(DEFAULT_RULES_JSON_PATH)
        assert local_vector_index.stats()["indexed_kb_docs"] == 113



