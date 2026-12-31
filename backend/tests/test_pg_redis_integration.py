"""真实容器生产栈集成测试（PostgreSQL pgvector:pg16 + Redis 7）。

运行方式（在 GitHub Actions CI 或本机 Docker 环境下）：
    RUN_PG_REDIS_INTEGRATION=1 \
    PG_ADMIN_DATABASE_URL="postgresql+psycopg://ocr_user:ocr_pass@127.0.0.1:5432/ocr_wrongbook" \
    PG_APP_DATABASE_URL="postgresql+psycopg://ocr_app:ocr_app_pass@127.0.0.1:5432/ocr_wrongbook" \
    REDIS_TEST_URL="redis://127.0.0.1:6379/3" \
    pytest tests/test_pg_redis_integration.py -v

未设置 RUN_PG_REDIS_INTEGRATION=1 时自动跳过，保证本地纯 SQLite 零依赖开发体验。
"""

from __future__ import annotations

import os
import time
from unittest.mock import patch

import numpy as np
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import sessionmaker

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PG_REDIS_INTEGRATION", "").strip() != "1",
    reason="未开启 RUN_PG_REDIS_INTEGRATION=1，跳过真实 PostgreSQL/Redis 容器集成测试",
)


def _pg_urls() -> tuple[str, str]:
    admin_url = os.environ["PG_ADMIN_DATABASE_URL"]
    app_url = os.environ["PG_APP_DATABASE_URL"]
    return admin_url, app_url


def test_real_postgresql_fail_closed_rls_and_non_superuser_isolation() -> None:
    """在真实 PostgreSQL 16 中验证：9 张表全部 ENABLE+FORCE RLS、非 SUPERUSER 账号受限、空上下文 Fail-Closed、跨租户读写双拦截。"""
    from app.core.security import hash_password
    from app.core.tenant import reset_pg_tenant_context, set_pg_tenant_context
    from app.models.question import WrongQuestion
    from app.models.tenant import Tenant
    from app.models.user import User

    admin_url, app_url = _pg_urls()
    app_engine = create_engine(app_url, pool_pre_ping=True)
    admin_engine = create_engine(admin_url, pool_pre_ping=True)
    AppSession = sessionmaker(bind=app_engine, autoflush=False, autocommit=False)
    AdminSession = sessionmaker(bind=admin_engine, autoflush=False, autocommit=False)

    required_tables = [
        "users",
        "exam_papers",
        "ocr_tasks",
        "wrong_questions",
        "review_logs",
        "knowledge_tags",
        "audit_logs",
        "question_embeddings",
        "password_reset_tokens",
    ]
    qa_id: int | None = None
    qb_id: int | None = None
    try:
        # 1. 验证连接账号 ocr_app 为非 SUPERUSER 且 NOBYPASSRLS，且全部 9 表均 ENABLE + FORCE RLS
        with app_engine.connect() as conn:
            role_row = conn.execute(
                text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
            ).one()
            assert role_row[1] is False, f"应用角色不得为 SUPERUSER: {role_row}"
            assert role_row[2] is False, f"应用角色不得拥有 BYPASSRLS: {role_row}"

            rls_rows = conn.execute(
                text(
                    "SELECT relname, relrowsecurity, relforcerowsecurity "
                    "FROM pg_class WHERE relname = ANY(:tables) AND relkind = 'r'"
                ),
                {"tables": required_tables},
            ).all()
            rls_map = {str(r[0]): (bool(r[1]), bool(r[2])) for r in rls_rows}
            for tbl in required_tables:
                assert rls_map.get(tbl) == (True, True), f"表 {tbl} 未同时开启 ENABLE+FORCE RLS: {rls_map.get(tbl)}"

        # 2. 用迁移账号准备两个租户、各一名学生及各自错题（先清理幂等重跑）
        with AdminSession() as db:
            db.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
            for tid, tname in [("ci_school_a", "CI测试学校A"), ("ci_school_b", "CI测试学校B")]:
                if db.get(Tenant, tid) is None:
                    db.add(Tenant(id=tid, name=tname))
            db.flush()

            ua = db.query(User).filter(User.username == "ci_rls_stu_a").first()
            if ua is None:
                ua = User(
                    username="ci_rls_stu_a",
                    password_hash=hash_password("Pass123456"),
                    display_name="租户A学生",
                    role="student",
                    tenant_id="ci_school_a",
                )
                db.add(ua)
            ub = db.query(User).filter(User.username == "ci_rls_stu_b").first()
            if ub is None:
                ub = User(
                    username="ci_rls_stu_b",
                    password_hash=hash_password("Pass123456"),
                    display_name="租户B学生",
                    role="student",
                    tenant_id="ci_school_b",
                )
                db.add(ub)
            db.flush()

            qa = WrongQuestion(user_id=ua.id, subject="数据结构", stem_text="CI_TENANT_A_ONLY 二叉树层次遍历")
            qb = WrongQuestion(user_id=ub.id, subject="数据结构", stem_text="CI_TENANT_B_ONLY 堆排序时间复杂度")
            db.add_all([qa, qb])
            db.commit()
            ua_id, ub_id, qa_id, qb_id = ua.id, ub.id, qa.id, qb.id

        # 3. Fail-Closed 校验：非 Superuser 未设任何租户上下文变量时，查询业务表必须返回 0 行
        with AppSession() as db:
            assert db.execute(text("SELECT count(*) FROM users")).scalar_one() == 0
            assert db.execute(text("SELECT count(*) FROM wrong_questions")).scalar_one() == 0

        # 4. 租户 A 上下文：仅可见租户 A 错题，绝对不可见租户 B 错题
        with AppSession() as db:
            tok = set_pg_tenant_context(db, tenant_id="ci_school_a", is_admin=False)
            try:
                visible_ids = {
                    int(r[0])
                    for r in db.execute(
                        text("SELECT id FROM wrong_questions WHERE id IN (:a, :b)"),
                        {"a": qa_id, "b": qb_id},
                    ).all()
                }
                assert qa_id in visible_ids
                assert qb_id not in visible_ids
            finally:
                reset_pg_tenant_context(tok)

        # 5. WITH CHECK 写防越权：在租户 A 上下文尝试向 wrong_questions 写入归属租户 B 用户的记录，必须被 PG RLS 拒绝
        with AppSession() as db:
            tok = set_pg_tenant_context(db, tenant_id="ci_school_a", is_admin=False)
            try:
                with pytest.raises(ProgrammingError) as exc_info:
                    db.execute(
                        text(
                            "INSERT INTO wrong_questions (user_id, subject, question_type, stem_text, answer_text, note_text, error_reason, mastery_level, wrong_count, next_review_at, created_at, updated_at) "
                            "VALUES (:uid, '高等数学', '解答题', '越权写入探测', '', '', '', 0, 1, NOW(), NOW(), NOW())"
                        ),
                        {"uid": ub_id},
                    )
                assert "row-level security" in str(exc_info.value).lower()
                db.rollback()
            finally:
                reset_pg_tenant_context(tok)
    finally:
        if qa_id is not None or qb_id is not None:
            with AdminSession() as db:
                db.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
                for qid in (qa_id, qb_id):
                    if qid is not None:
                        db.execute(text("DELETE FROM wrong_questions WHERE id = :qid"), {"qid": qid})
                db.commit()
        app_engine.dispose()
        admin_engine.dispose()


def test_real_pgvector_hnsw_dense_semantic_cosine_search() -> None:
    """在真实 PostgreSQL pgvector 中验证：稠密语义向量写入 embedding_vec 列、`<=>` 余弦距离排序与同义词召回。"""
    from app.core.security import hash_password
    from app.core.tenant import reset_pg_tenant_context, set_pg_tenant_context
    from app.models.question import WrongQuestion
    from app.models.question_embedding import EMBEDDING_DIM, QuestionEmbedding
    from app.models.tenant import Tenant
    from app.models.user import User
    from app.services.vector_index import (
        OpenAiPersistentEncoder,
        PgVectorPersistentRetriever,
        local_vector_index,
        sync_question_embedding,
    )

    admin_url, app_url = _pg_urls()
    admin_engine = create_engine(admin_url, pool_pre_ping=True)
    app_engine = create_engine(app_url, pool_pre_ping=True)
    AdminSession = sessionmaker(bind=admin_engine, autoflush=False, autocommit=False)
    AppSession = sessionmaker(bind=app_engine, autoflush=False, autocommit=False)

    q_target_id: int | None = None
    q_other_id: int | None = None
    try:
        # 1. 验证 pgvector 扩展与 HNSW 索引真实存在于 PostgreSQL
        with admin_engine.connect() as conn:
            ext = conn.execute(text("SELECT extname FROM pg_extension WHERE extname = 'vector'")).scalar_one_or_none()
            assert ext == "vector", "pgvector 扩展未在 PostgreSQL 中启用"
            idx_def = conn.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE tablename = 'question_embeddings' AND indexname = 'ix_question_embeddings_hnsw_cosine'"
                )
            ).scalar_one_or_none()
            assert idx_def is not None and "hnsw" in idx_def.lower() and "vector_cosine_ops" in idx_def.lower()

        # 2. 准备租户与两道同科不同语义的错题
        with AdminSession() as db:
            db.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
            if db.get(Tenant, "ci_pgvec_tenant") is None:
                db.add(Tenant(id="ci_pgvec_tenant", name="CI向量测试租户"))
                db.flush()
            u = db.query(User).filter(User.username == "ci_pgvec_stu").first()
            if u is None:
                u = User(
                    username="ci_pgvec_stu",
                    password_hash=hash_password("Pass123456"),
                    display_name="向量测试学生",
                    role="student",
                    tenant_id="ci_pgvec_tenant",
                )
                db.add(u)
                db.flush()
            q_target = WrongQuestion(
                user_id=u.id,
                subject="数据结构",
                stem_text="请说明二叉树按层访问如何借助队列实现。",
                answer_text="逐层入队出队",
            )
            q_other = WrongQuestion(
                user_id=u.id,
                subject="数据结构",
                stem_text="哈希表发生冲突时开放定址法与拉链法如何选择？",
                answer_text="拉链法适合高负载因子",
            )
            db.add_all([q_target, q_other])
            db.commit()
            uid, q_target_id, q_other_id = u.id, q_target.id, q_other.id

        # 3. 通过非 Superuser 账号在租户 RLS 上下文下写入稠密语义向量并执行真实 PG `<=>` 检索
        rng = np.random.default_rng(4096)
        v_bfs = rng.normal(size=512).astype(np.float32)
        v_bfs /= np.linalg.norm(v_bfs)
        v_hash = rng.normal(size=512).astype(np.float32)
        v_hash -= float(np.dot(v_hash, v_bfs)) * v_bfs
        v_hash /= np.linalg.norm(v_hash)

        def _fake_embed(texts: list[str]) -> np.ndarray:
            out = []
            for t in texts:
                if any(k in t.lower() for k in ("按层", "bfs", "广度优先")):
                    out.append(v_bfs)
                else:
                    out.append(v_hash)
            return np.vstack(out).astype(np.float32)

        encoder = OpenAiPersistentEncoder(
            api_base="https://api.openai.com/v1",
            api_key="sk-ci-pgvector-dummy",
            model="text-embedding-3-small",
            dim=EMBEDDING_DIM,
        )

        with (
            patch.object(encoder, "_request_remote_embeddings", side_effect=_fake_embed),
            patch("app.services.vector_index.get_persistent_encoder", return_value=encoder),
        ):
            with AppSession() as db:
                tok = set_pg_tenant_context(db, tenant_id="ci_pgvec_tenant", is_admin=False)
                try:
                    qt = db.get(WrongQuestion, q_target_id)
                    qo = db.get(WrongQuestion, q_other_id)
                    assert qt is not None and qo is not None
                    sync_question_embedding(db, qt)
                    sync_question_embedding(db, qo)
                    db.commit()

                    # 确认真实 pgvector embedding_vec 列非空
                    non_null_cnt = db.execute(
                        text(
                            "SELECT count(*) FROM question_embeddings "
                            "WHERE question_id IN (:a, :b) AND embedding_vec IS NOT NULL"
                        ),
                        {"a": q_target_id, "b": q_other_id},
                    ).scalar_one()
                    assert non_null_cnt == 2

                    # 零字面重合的同义词查询走真实 PostgreSQL `<=>` 余弦距离排序
                    retriever = PgVectorPersistentRetriever(fallback=local_vector_index)
                    hits, _ = retriever.search_user_questions(
                        db=db,
                        user_id=uid,
                        query="BFS 广度优先遍历步骤",
                        subject="数据结构",
                        top_k=2,
                    )
                    assert len(hits) >= 1
                    assert hits[0]["question_id"] == q_target_id
                    assert hits[0]["score"] > 0.75
                    emb = db.get(QuestionEmbedding, q_target_id)
                    assert emb is not None and emb.embedding_model == "openai:text-embedding-3-small"
                finally:
                    reset_pg_tenant_context(tok)
    finally:
        if q_target_id is not None or q_other_id is not None:
            with AdminSession() as db:
                db.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
                for qid in (q_target_id, q_other_id):
                    if qid is not None:
                        db.execute(text("DELETE FROM question_embeddings WHERE question_id = :qid"), {"qid": qid})
                        db.execute(text("DELETE FROM wrong_questions WHERE id = :qid"), {"qid": qid})
                db.commit()
        admin_engine.dispose()
        app_engine.dispose()


def test_real_redis_lua_sliding_window_and_tenant_scoped_cache_invalidation() -> None:
    """在真实 Redis 7 中验证：Lua EVALSHA 原子滑动窗口限流与按租户精准前缀缓存失效。"""
    import redis as redis_lib

    from app.core.rate_limit import RedisSlidingWindowRateLimiter
    from app.infra.cache import RedisCacheBackend, invalidate_user_analytics_cache

    redis_url = os.environ["REDIS_TEST_URL"]
    cache = RedisCacheBackend(redis_url=redis_url, key_prefix="ci_test_cache:")
    cache.clear_all()

    # 1. 验证按租户精准前缀失效：清理 school_a 绝不影响 school_b 的班级排行缓存
    cache.set_json("analytics:overview:101:all", {"total": 10}, ttl_seconds=60)
    cache.set_json("analytics:class_top:school_a:math", {"top": [1, 2]}, ttl_seconds=60)
    cache.set_json("analytics:class_top:school_b:math", {"top": [9, 8]}, ttl_seconds=60)

    with patch("app.infra.cache.get_cache", return_value=cache):
        invalidate_user_analytics_cache(user_id=101, tenant_id="school_a")

    assert cache.get_json("analytics:overview:101:all") is None
    assert cache.get_json("analytics:class_top:school_a:math") is None
    assert cache.get_json("analytics:class_top:school_b:math") == {"top": [9, 8]}
    cache.clear_all()

    # 2. 验证真实 Redis Lua EVALSHA 原子滑动窗口限流：配额内放行、超限精确阻断、窗口滑过后恢复
    raw_client = redis_lib.Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=2)
    limiter = RedisSlidingWindowRateLimiter(redis_client=raw_client, key_prefix="ci_test_rl:")
    limiter.reset()
    scope_key = f"ci_lua_probe:{int(time.time() * 1000)}"
    ok1, wait1 = limiter.check_and_consume(scope_key, limit=3, window_seconds=2)
    ok2, wait2 = limiter.check_and_consume(scope_key, limit=3, window_seconds=2)
    ok3, wait3 = limiter.check_and_consume(scope_key, limit=3, window_seconds=2)
    ok4, retry_after = limiter.check_and_consume(scope_key, limit=3, window_seconds=2)

    assert (ok1, ok2, ok3) == (True, True, True)
    assert (wait1, wait2, wait3) == (0, 0, 0)
    assert ok4 is False and retry_after >= 1
    assert limiter.blocked_total >= 1

    # 等待滑动窗口过期后恢复放行
    time.sleep(2.2)
    ok5, wait5 = limiter.check_and_consume(scope_key, limit=3, window_seconds=2)
    assert ok5 is True and wait5 == 0
    limiter.reset()
