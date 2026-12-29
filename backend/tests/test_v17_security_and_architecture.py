"""v1.7.0 安全加固、纯 ASGI 中间件、服务层与检索/流式性能优化 TDD 回归测试。"""

import io
from unittest.mock import MagicMock

from PIL import Image
from sqlalchemy import text

from app.core.config import get_settings
from app.core.response import BusinessException
from app.core.tenant import _PG_RLS_CONTEXT, normalize_tenant_id, set_pg_tenant_context


def _make_png_bytes(color: tuple[int, int, int] = (240, 240, 240)) -> bytes:
    img = Image.new("RGB", (64, 64), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _register_and_login(
    client,
    username: str,
    password: str = "Pass123456",
    role: str = "student",
    tenant_id: str = "default",
) -> dict[str, str]:
    from tests.conftest import ensure_test_tenant

    if tenant_id != "default":
        ensure_test_tenant(tenant_id, teacher_invite_code=get_settings().TEACHER_INVITE_CODE)
    payload: dict = {
        "username": username,
        "password": password,
        "display_name": username,
        "role": role,
        "tenant_id": tenant_id,
    }
    if role == "teacher":
        payload["invite_code"] = get_settings().TEACHER_INVITE_CODE
    r_reg = client.post("/api/v1/auth/register", json=payload)
    assert r_reg.status_code == 200, r_reg.text
    r_login = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r_login.status_code == 200, r_login.text
    token = r_login.json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_teacher_cross_tenant_idor_blocked_on_question_ai_and_stream(client):
    """P0-1: 租户 A 教师不得通过遍历 question_id 访问租户 B 学生错题详情、AI 诊断或流式答疑。"""
    headers_stu_b = _register_and_login(client, "stu_tb_idor", role="student", tenant_id="tenant_b")
    headers_tea_a = _register_and_login(client, "tea_ta_idor", role="teacher", tenant_id="tenant_a")
    headers_tea_b = _register_and_login(client, "tea_tb_idor", role="teacher", tenant_id="tenant_b")

    # 租户 B 学生创建错题并上传原图
    r_create = client.post(
        "/api/v1/questions",
        headers=headers_stu_b,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "求极限 lim(x->0) sin(x)/x，机密租户B错题",
            "answer_text": "1",
            "error_reason": "concept_unclear",
            "note_text": "学生B的私密笔记",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )
    assert r_create.status_code == 200, r_create.text
    qid = r_create.json()["data"]["question"]["id"]

    r_img = client.post(
        f"/api/v1/questions/{qid}/image",
        headers=headers_stu_b,
        files={"file": ("secret_b.png", _make_png_bytes((200, 100, 100)), "image/png")},
    )
    assert r_img.status_code == 200, r_img.text

    # 1. 同租户 B 教师可读（且学生私密笔记已脱敏）
    r_same = client.get(f"/api/v1/questions/{qid}", headers=headers_tea_b)
    assert r_same.status_code == 200, r_same.text
    assert r_same.json()["data"]["note_text"] == ""

    # 2. 跨租户 A 教师访问 get_question 必须 403 拒绝
    r_cross_get = client.get(f"/api/v1/questions/{qid}", headers=headers_tea_a)
    assert r_cross_get.status_code == 403, f"跨租户教师竟然读取成功: {r_cross_get.status_code} {r_cross_get.text}"

    # 3. 跨租户 A 教师携带租户 B 的 question_id 调用 ai_suggest 必须 403 拒绝
    r_cross_suggest = client.post(
        "/api/v1/questions/ai-suggest",
        headers=headers_tea_a,
        json={
            "subject": "高等数学",
            "stem_text": "求极限",
            "mode": "auto",
            "question_id": qid,
        },
    )
    assert r_cross_suggest.status_code == 403, f"跨租户教师 ai_suggest 越权成功: {r_cross_suggest.status_code}"

    # 4. 跨租户 A 教师携带租户 B 的 question_id 调用 ai_chat_stream 必须 403 拒绝
    r_cross_stream = client.post(
        "/api/v1/questions/ai-chat/stream",
        headers=headers_tea_a,
        json={
            "subject": "高等数学",
            "stem_text": "求极限",
            "question": "帮我解析图片",
            "mode": "auto",
            "question_id": qid,
        },
    )
    assert r_cross_stream.status_code == 403, f"跨租户教师 ai_chat_stream 越权成功: {r_cross_stream.status_code}"


def test_register_rejects_invalid_tenant_id_strictly(client):
    """P0-3: 注册显式传入非法 tenant_id 时必须 400 拒绝，而非静默归并到 default。"""
    r_bad = client.post(
        "/api/v1/auth/register",
        json={
            "username": "bad_tenant_user",
            "password": "Pass123456",
            "display_name": "非法租户用户",
            "role": "student",
            "tenant_id": "invalid tenant!@#",
        },
    )
    assert r_bad.status_code == 400, f"非法 tenant_id 未被拒绝: {r_bad.status_code} {r_bad.text}"

    # 严格模式函数契约校验
    try:
        normalize_tenant_id("../escape", strict=True)
        assert False, "normalize_tenant_id(strict=True) 应拒绝非法字符"
    except BusinessException as exc:
        assert exc.http_status == 400


def test_pg_rls_context_resets_after_request_and_fails_closed(client):
    """P0-2: 请求结束后 _PG_RLS_CONTEXT 必须归零（防管理员 bypass 泄露），且 PG 设置失败必须 Fail-Closed。"""
    headers_tea = _register_and_login(client, "tea_rls_ctx_check", role="teacher", tenant_id="tenant_rls")
    r_me = client.get("/api/v1/auth/me", headers=headers_tea)
    assert r_me.status_code == 200
    assert _PG_RLS_CONTEXT.get() is None, f"请求结束后 ContextVar 泄露残留: {_PG_RLS_CONTEXT.get()}"

    # 模拟 PostgreSQL 连接执行 set_config 失败 -> 必须 Fail-Closed 抛 BusinessException(500)
    fake_db = MagicMock()
    fake_bind = MagicMock()
    fake_bind.dialect.name = "postgresql"
    fake_db.get_bind.return_value = fake_bind
    fake_db.execute.side_effect = RuntimeError("pg connection broken")

    try:
        set_pg_tenant_context(fake_db, "tenant_x", is_admin=False)
        assert False, "PG RLS 设置失败时必须 Fail-Closed 抛异常"
    except BusinessException as exc:
        assert exc.http_status == 500
    finally:
        _PG_RLS_CONTEXT.set(None)


def test_pure_asgi_middleware_order_and_app_version(client):
    """P0-4: ObservabilityMiddleware 位于最外层、版本为 2.0.0、EdgeStaticCacheMiddleware 为纯 ASGI。"""
    from starlette.middleware.base import BaseHTTPMiddleware

    from app.core.observability import ObservabilityMiddleware
    from app.main import EdgeStaticCacheMiddleware, create_app

    app = create_app()
    assert app.version == "2.0.0"
    assert not issubclass(ObservabilityMiddleware, BaseHTTPMiddleware)
    assert not issubclass(EdgeStaticCacheMiddleware, BaseHTTPMiddleware)

    # FastAPI user_middleware[0] 是最外层中间件（最后调用 add_middleware 注册的）
    outermost = app.user_middleware[0].cls
    assert outermost is ObservabilityMiddleware, f"最外层应为 ObservabilityMiddleware，实际为 {outermost}"

    # 即使访问不存在路由返回 404，也必须携带 X-Request-ID 与 X-Response-Time-Ms
    r_404 = client.get("/api/v1/nonexistent-v17-probe")
    assert r_404.status_code == 404
    assert r_404.headers.get("X-Request-ID")
    assert r_404.headers.get("X-Response-Time-Ms")


def test_replace_question_image_cleans_orphan_and_preserves_index(client):
    """P1-2: 替换错题图片必须清理无其他引用的旧孤儿文件，且 wrong_questions.source_img_url 必须建有索引。"""
    from sqlalchemy import inspect as sa_inspect

    from app.infra.database import engine
    from app.infra.storage import StorageBackend, get_storage

    # 校验 ORM 模型与表结构在 source_img_url 上建有索引
    indexes = sa_inspect(engine).get_indexes("wrong_questions")
    indexed_cols = {col for idx in indexes for col in (idx.get("column_names") or [])}
    assert "source_img_url" in indexed_cols, f"wrong_questions.source_img_url 缺少索引: {indexes}"

    headers = _register_and_login(client, "stu_orphan_replace", role="student", tenant_id="default")
    r_q = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "孤儿图替换测试题：求积分 int x dx",
            "answer_text": "0.5 x^2 + C",
            "error_reason": "calculation_error",
            "note_text": "",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )
    assert r_q.status_code == 200
    qid = r_q.json()["data"]["question"]["id"]

    # 第一次上传图片
    r_img1 = client.post(
        f"/api/v1/questions/{qid}/image",
        headers=headers,
        files={"file": ("v1.png", _make_png_bytes((100, 120, 140)), "image/png")},
    )
    assert r_img1.status_code == 200
    url1 = r_img1.json()["data"]["source_img_url"].split("?")[0]
    parsed1 = StorageBackend.parse_api_url(url1)
    assert parsed1 is not None
    assert get_storage().read_bytes(parsed1[0], parsed1[1])

    # 第二次替换图片 -> 旧图无其他引用必须从磁盘物理清理
    r_img2 = client.post(
        f"/api/v1/questions/{qid}/image",
        headers=headers,
        files={"file": ("v2.png", _make_png_bytes((20, 200, 80)), "image/png")},
    )
    assert r_img2.status_code == 200
    url2 = r_img2.json()["data"]["source_img_url"].split("?")[0]
    assert url2 != url1
    try:
        get_storage().read_bytes(parsed1[0], parsed1[1])
        assert False, f"替换图片后旧孤儿文件未被清理: {url1}"
    except (FileNotFoundError, BusinessException):
        pass


def test_atomic_increment_wrong_count_and_multilevel_tag_tree_filter(client):
    """P1-2/P1-5: 原子累加错次与三级及以上知识点标签树递归筛选。"""
    from app.infra.database import SessionLocal
    from app.models.tag import KnowledgeTag

    headers = _register_and_login(client, "stu_tree_atomic", role="student", tenant_id="default")

    # 构造三级标签树: 根(微积分树) -> 中间(一元微分) -> 叶子(洛必达法则v17)
    with SessionLocal() as db:
        t1 = KnowledgeTag(name="微积分树v17", subject="高等数学", parent_id=None)
        db.add(t1)
        db.flush()
        t2 = KnowledgeTag(name="一元微分v17", subject="高等数学", parent_id=t1.id)
        db.add(t2)
        db.flush()
        t3 = KnowledgeTag(name="洛必达法则v17", subject="高等数学", parent_id=t2.id)
        db.add(t3)
        db.commit()
        root_id, leaf_id = t1.id, t3.id

    r_q = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "三级标签递归筛选测试题：求 lim (e^x - 1)/x",
            "answer_text": "1",
            "error_reason": "concept_unclear",
            "note_text": "",
            "mastery_level": 3,
            "tag_ids": [leaf_id],
            "ignore_duplicate": True,
        },
    )
    assert r_q.status_code == 200
    qid = r_q.json()["data"]["question"]["id"]

    # 按一级根标签筛选必须命中挂在三级叶子上的错题
    r_list = client.get(f"/api/v1/questions?tag_id={root_id}", headers=headers)
    assert r_list.status_code == 200
    hit_ids = [item["id"] for item in r_list.json()["data"]["items"]]
    assert qid in hit_ids, f"三级标签递归筛选未命中: root={root_id}, leaf={leaf_id}, hits={hit_ids}"

    # 连续两次原子累加错次
    r_inc1 = client.post(f"/api/v1/questions/{qid}/increment-wrong", headers=headers, json={"note_text": "二刷粗心"})
    r_inc2 = client.post(f"/api/v1/questions/{qid}/increment-wrong", headers=headers, json={"note_text": "三刷复盘"})
    assert r_inc1.status_code == 200 and r_inc2.status_code == 200
    assert r_inc2.json()["data"]["wrong_count"] == 3
    assert r_inc2.json()["data"]["mastery_level"] == 1


def test_vector_retriever_caches_user_tfidf_and_supports_dense_user_questions(client):
    """P1-3: 用户错题 TF-IDF 相同语料必须命中缓存不重训，且在线 Embedding 检索器真正覆盖用户错题库。"""
    from unittest.mock import patch

    from app.infra.database import SessionLocal
    from app.models.user import User
    from app.services.vector_index import OpenAICompatibleEmbeddingRetriever, TfidfLocalRetriever

    headers = _register_and_login(client, "stu_vec_cache", role="student", tenant_id="default")
    for stem in ("利用泰勒展开求极限 sin x - x", "利用洛必达法则求 0/0 型极限"):
        r = client.post(
            "/api/v1/questions",
            headers=headers,
            json={
                "subject": "高等数学",
                "question_type": "calculation",
                "stem_text": stem,
                "answer_text": "答案略",
                "error_reason": "concept_unclear",
                "note_text": "",
                "mastery_level": 2,
                "tag_ids": [],
                "ignore_duplicate": True,
            },
        )
        assert r.status_code == 200

    with SessionLocal() as db:
        user = db.query(User).filter(User.username == "stu_vec_cache").first()
        assert user is not None

        # 1. 本地 TF-IDF 两次查询同一语料：第二次必须命中缓存，不再重新 fit_transform
        retriever = TfidfLocalRetriever()
        with patch("app.services.vector_index.TfidfVectorizer.fit_transform", wraps=None) as _mock_unused:
            pass

        fit_calls = 0
        from sklearn.feature_extraction.text import TfidfVectorizer as _OrigVec

        orig_fit = _OrigVec.fit_transform

        def _counting_fit(self_v, raw_docs, y=None):
            nonlocal fit_calls
            fit_calls += 1
            return orig_fit(self_v, raw_docs, y)

        with patch.object(_OrigVec, "fit_transform", _counting_fit):
            hits1, _ = retriever.search_user_questions(db, user.id, "泰勒展开", subject="高等数学", enable_intent_routing=False)
            hits2, _ = retriever.search_user_questions(db, user.id, "洛必达法则", subject="高等数学", enable_intent_routing=False)
        assert len(hits1) >= 1 and len(hits2) >= 1
        assert fit_calls == 1, f"相同语料两次检索应命中缓存只拟合 1 次，实际拟合了 {fit_calls} 次"

        # 2. 在线稠密 Embedding 检索器：对用户错题真正调用 embed_fn 并按余弦相似度排序
        embed_calls: list[list[str]] = []

        def fake_embed(texts: list[str]) -> list[list[float]]:
            embed_calls.append(list(texts))
            out = []
            for t in texts:
                if "泰勒" in t:
                    out.append([1.0, 0.0, 0.0])
                elif "洛必达" in t:
                    out.append([0.0, 1.0, 0.0])
                else:
                    out.append([0.0, 0.0, 1.0])
            return out

        dense = OpenAICompatibleEmbeddingRetriever(
            fallback=retriever,
            api_base="https://example.invalid/v1",
            api_key="test-key",
            embed_fn=fake_embed,
        )
        dense_hits, _ = dense.search_user_questions(db, user.id, "泰勒", subject="高等数学", enable_intent_routing=False)
        assert len(dense_hits) >= 1
        assert "泰勒" in dense_hits[0]["stem_text"]
        assert len(embed_calls) >= 2, "在线 Embedding 检索器未对用户错题调用 embed_fn"


def test_ai_chat_stream_is_async_and_streams_sse_events(client):
    """P1-3: ai_chat_stream 必须为异步路由（不阻塞 FastAPI 线程池）且正常逐块输出 SSE 事件。"""
    import inspect

    from app.api.v1.questions import ai_chat_stream

    assert inspect.iscoroutinefunction(ai_chat_stream), "ai_chat_stream 应为 async def 避免阻塞线程池"

    headers = _register_and_login(client, "stu_async_sse", role="student", tenant_id="default")
    with client.stream(
        "POST",
        "/api/v1/questions/ai-chat/stream",
        headers=headers,
        json={
            "subject": "高等数学",
            "stem_text": "求极限 lim(x->0) sin(x)/x",
            "question": "为什么要这样算？",
            "mode": "offline",
        },
    ) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        body = "".join(resp.iter_text())
        assert '"delta":' in body
        assert '"done": true' in body


def test_agent_memory_persists_question_cards_and_purges_deleted_card(client):
    """P1-4: Agent 会话记忆快照必须保留历史原图卡片与 display_mode（刷新不退化为纯文本），删题时同步剔除。"""
    headers = _register_and_login(client, "stu_card_persist", role="student", tenant_id="default")
    r_q = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "刷新持久化测试题：求导数 d/dx (x^3)",
            "answer_text": "3x^2",
            "error_reason": "concept_unclear",
            "note_text": "",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )
    assert r_q.status_code == 200
    qid = r_q.json()["data"]["question"]["id"]

    r_img = client.post(
        f"/api/v1/questions/{qid}/image",
        headers=headers,
        files={"file": ("card.png", _make_png_bytes((180, 220, 250)), "image/png")},
    )
    assert r_img.status_code == 200

    sid = "sess_persist_cards_v17"
    r_chat = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "给我看我错题本里最新的带图错题", "session_id": sid, "mode": "offline"},
    )
    assert r_chat.status_code == 200, r_chat.text
    assert len(r_chat.json()["data"]["question_cards"]) == 1

    # 模拟前端页面刷新：读取 /api/v1/agent/sessions/{sid}/memory
    r_mem = client.get(f"/api/v1/agent/sessions/{sid}/memory", headers=headers)
    assert r_mem.status_code == 200, r_mem.text
    history = r_mem.json()["data"]["history"]
    assistant_turns = [h for h in history if h["role"] == "assistant"]
    assert len(assistant_turns) >= 1
    last_ai = assistant_turns[-1]
    assert last_ai.get("display_mode") == "cards_only"
    assert len(last_ai.get("question_cards") or []) == 1
    assert last_ai["question_cards"][0]["question_id"] == qid
    # 校验刷新读取历史卡片时签名 URL 可正常访问且不会返回过期旧签名
    restored_img_url = last_ai["question_cards"][0]["source_img_url"]
    assert "sig=" in restored_img_url
    r_img_fetch = client.get(restored_img_url, headers=headers)
    assert r_img_fetch.status_code == 200, f"历史恢复卡片签名原图访问失败: {r_img_fetch.status_code}"

    # 删除该错题后，再次读取记忆快照必须同步清除已删卡片（绝不复活）
    r_del = client.delete(f"/api/v1/questions/{qid}", headers=headers)
    assert r_del.status_code == 200
    r_mem2 = client.get(f"/api/v1/agent/sessions/{sid}/memory", headers=headers)
    assert r_mem2.status_code == 200
    history2 = r_mem2.json()["data"]["history"]
    for h in history2:
        for card in h.get("question_cards") or []:
            assert card.get("question_id") != qid, "已删除错题卡片在刷新记忆中复活！"


