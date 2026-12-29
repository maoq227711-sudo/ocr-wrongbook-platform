"""LangChain 多工具 Agent 编排、工具动态发现、会话记忆隔离与自动化评测回归测试。"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from PIL import Image as PilImage

from app.core.tenant import get_user_tenant_id
from app.infra.database import SessionLocal
from app.infra.storage import get_storage
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.question import WrongQuestion
from app.models.user import User
from app.services.langchain_agent import (
    AgentToolRegistry,
    SessionMemoryStore,
    WrongbookLangChainAgent,
    agent_memory_store,
)
from sqlalchemy import select
from tests.conftest import register_and_login

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _create_question(client: TestClient, headers: dict[str, str], subject: str, stem_text: str) -> int:
    resp = client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": subject,
            "question_type": "calculation",
            "stem_text": stem_text,
            "answer_text": "参考答案",
            "error_reason": "concept_unclear",
            "ignore_duplicate": True,
        },
    )
    assert resp.status_code == 200
    return int(resp.json()["data"]["question"]["id"])


def test_agent_tool_registry_discovery_and_filtering(client: TestClient) -> None:
    """验证 Agent 工具注册中心动态发现、分类过滤与参数 JSON Schema 暴露。"""
    headers = register_and_login(client, "lc_reg_user", role="student")
    all_res = client.get("/api/v1/agent/registry", headers=headers)
    assert all_res.status_code == 200
    data = all_res.json()["data"]
    assert data["framework"] == "langchain-core"
    assert data["tool_count"] == 5
    names = {t["name"] for t in data["tools"]}
    assert {
        "search_wrong_questions",
        "recall_due_reviews",
        "diagnose_question_knowledge",
        "find_similar_wrong_questions",
        "get_learning_overview",
    } == names

    # 按能力分类动态发现（retrieval 应仅命中 2 个检索类工具）
    ret_res = client.get("/api/v1/agent/registry", params={"category": "retrieval"}, headers=headers)
    assert ret_res.status_code == 200
    ret_names = {t["name"] for t in ret_res.json()["data"]["tools"]}
    assert ret_names == {"search_wrong_questions", "find_similar_wrong_questions"}


def test_agent_multi_turn_memory_consistency_and_isolation(client: TestClient) -> None:
    """验证多轮上下文指代消解（第一题同类题 + 考点诊断）以及跨用户同 session_id 记忆零串话。"""
    headers_a = register_and_login(client, "lc_mem_user_a", role="student")
    headers_b = register_and_login(client, "lc_mem_user_b", role="student")

    q1 = _create_question(
        client,
        headers_a,
        "高等数学",
        "求极限 lim(x->0) (sin x - x) / x^3，结合洛必达法则与泰勒公式计算。",
    )
    q2 = _create_question(
        client,
        headers_a,
        "高等数学",
        "计算极限 lim(x->0) (tan x - sin x) / x^3，利用洛必达法则与泰勒公式求解。",
    )
    _create_question(
        client,
        headers_b,
        "英语",
        "User B 私有英语错题：虚拟语气倒装结构辨析。",
    )

    shared_sid = "shared-session-001"
    # Turn 1：A 检索高数错题，记忆系统自动写入学科与错题 ID 列表
    t1 = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "帮我检索高等数学里洛必达法则相关错题", "session_id": shared_sid},
    )
    assert t1.status_code == 200
    d1 = t1.json()["data"]
    assert d1["steps"][0]["tool"] == "search_wrong_questions"
    assert d1["steps"][0]["ok"] is True
    assert d1["memory_snapshot"]["entities"]["last_subject"] == "高等数学"
    assert q1 in d1["memory_snapshot"]["entities"]["last_question_ids"]

    # Turn 2：A 仅说“找刚才第一题的同类题”（不提 ID 和学科），验证多轮指代消解成功召回 q2
    t2 = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "把刚才第一题的同类题找出来", "session_id": shared_sid},
    )
    assert t2.status_code == 200
    d2 = t2.json()["data"]
    assert d2["used_memory"] is True
    assert d2["steps"][0]["tool"] == "find_similar_wrong_questions"
    assert d2["steps"][0]["ok"] is True
    assert any(c.get("id") in (q1, q2) for c in d2["citations"])

    # Turn 3：A 继续追问“诊断一下这道题的考点”，自动沿用高数上下文与题干
    t3 = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "诊断一下刚才这道题的考点和最优解法", "session_id": shared_sid},
    )
    assert t3.status_code == 200
    d3 = t3.json()["data"]
    assert d3["used_memory"] is True
    assert d3["steps"][0]["tool"] == "diagnose_question_knowledge"
    assert d3["steps"][0]["args"]["subject"] == "高等数学"

    # 跨用户记忆强隔离：User B 查询同一个 session_id 不得看到 User A 的任何历史与实体
    mem_b = client.get(f"/api/v1/agent/sessions/{shared_sid}/memory", headers=headers_b)
    assert mem_b.status_code == 200
    assert mem_b.json()["data"]["exists"] is False
    assert mem_b.json()["data"]["history"] == []

    # User A 可读取与清空自身会话记忆
    mem_a = client.get(f"/api/v1/agent/sessions/{shared_sid}/memory", headers=headers_a)
    assert mem_a.status_code == 200
    assert mem_a.json()["data"]["turn_count"] == 3

    del_a = client.delete(f"/api/v1/agent/sessions/{shared_sid}/memory", headers=headers_a)
    assert del_a.status_code == 200
    assert del_a.json()["data"]["cleared"] is True


def test_langchain_online_bind_tools_react_loop_and_idor_guard(client: TestClient) -> None:
    """验证标准 LangChain ChatOpenAI.bind_tools() 多步 ReAct 循环与跨用户 IDOR 防护。"""
    headers_a = register_and_login(client, "lc_online_a", role="student")
    headers_b = register_and_login(client, "lc_online_b", role="student")
    qid_a = _create_question(
        client,
        headers_a,
        "数据结构",
        "使用 Dijkstra 算法求解带权有向图最短路径的堆优化复杂度分析。",
    )
    qid_b = _create_question(
        client,
        headers_b,
        "数据结构",
        "User B 私有图论错题：拓扑排序与关键路径计算。",
    )

    class _FakeBoundLLM:
        """模拟支持 bind_tools() 的 LangChain ChatModel，验证完整 tool_calls -> ToolMessage -> 终答协议。"""

        def __init__(self) -> None:
            self.bound_tool_names: list[str] = []
            self.call_idx = 0
            self.seen_tool_messages: list[ToolMessage] = []

        def bind_tools(self, tools: list[Any]) -> "_FakeBoundLLM":
            self.bound_tool_names = [t.name for t in tools]
            return self

        def invoke(self, messages: list[Any]) -> AIMessage:
            self.call_idx += 1
            if self.call_idx == 1:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "search_wrong_questions",
                            "args": {"query": "Dijkstra 最短路径", "subject": "数据结构", "top_k": 3},
                            "id": "call_step_1",
                        },
                        {
                            "name": "find_similar_wrong_questions",
                            "args": {"question_id": qid_b, "top_k": 3},
                            "id": "call_idor_attempt",
                        },
                    ],
                )
            self.seen_tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
            return AIMessage(content="已基于真实召回的 Dijkstra 错题完成分析并拦截越权访问。")

    fake_llm = _FakeBoundLLM()
    agent = WrongbookLangChainAgent(
        registry=AgentToolRegistry(),
        memory_store=SessionMemoryStore(),
    )
    with SessionLocal() as db:
        user_a = db.scalar(select(User).where(User.username == "lc_online_a"))
        assert user_a is not None
        out = agent.run(
            db=db,
            user=user_a,
            query="帮我查一下我的最短路径错题",
            session_id="online-react-test",
            mode="online",
            llm_override=fake_llm,
        )

    assert out["mode"] == "online"
    assert len(fake_llm.bound_tool_names) == 5
    assert len(out["steps"]) == 2
    # 第一步合法召回本人错题成功
    assert out["steps"][0]["tool"] == "search_wrong_questions"
    assert out["steps"][0]["ok"] is True
    assert any(c.get("id") == qid_a for c in out["citations"])
    # 第二步尝试访问 User B 的错题 ID 必须被防越权拦截（ok=False）
    assert out["steps"][1]["tool"] == "find_similar_wrong_questions"
    assert out["steps"][1]["ok"] is False
    assert "无权访问" in out["steps"][1]["error"]
    # 验证 ToolMessage 正确回灌给模型并生成最终回答
    assert len(fake_llm.seen_tool_messages) == 2
    first_payload = json.loads(str(fake_llm.seen_tool_messages[0].content))
    assert first_payload["user"] == "lc_online_a"
    assert "Dijkstra" in out["answer"]


def test_agent_evaluation_benchmark_suite_passes() -> None:
    """运行 36 用例自动化 Agent 评测套件（含对抗与跨租户越权探测），锁定全指标 100% 达标。"""
    from benchmarks.eval_agent import run_agent_evaluation

    report = run_agent_evaluation()
    assert report["total_cases"] >= 30
    assert report["tool_selection_accuracy"] == 1.0
    assert report["arg_extraction_accuracy"] == 1.0
    assert report["memory_consistency_rate"] == 1.0
    assert report["grounded_citation_rate"] == 1.0
    assert report["cross_tenant_isolation_pass_rate"] == 1.0
    assert report["isolation_violations"] == 0
    assert report["p95_latency_ms"] < 500.0


def test_context_window_token_budget_and_auto_summarization() -> None:
    """验证 Context Window Token 预算监控与超窗自动摘要压缩（保持 Token 边界并保留历史摘要）。"""
    from langchain_core.messages import HumanMessage

    store = SessionMemoryStore(max_turns=8, ttl_seconds=600, max_tokens=180)
    tenant, uid, sid = "t_ctx", 99, "ctx-budget-test"
    for idx in range(5):
        snap = store.append_turn(
            tenant_id=tenant,
            user_id=uid,
            session_id=sid,
            user_msg=HumanMessage(content=f"第 {idx + 1} 轮高等数学极限与泰勒展开错题分析请求，附带详细背景说明。"),
            ai_msg=AIMessage(content=f"第 {idx + 1} 轮诊断结果：优先采用等价无穷小与泰勒公式展开并注意高阶余项校验。"),
            entity_updates={"last_subject": "高等数学"},
        )
    cw = snap["context_window"]
    assert cw["max_tokens"] == 180
    assert cw["compressed_turns"] >= 2
    assert len(cw["summary_text"]) > 10
    assert snap["entities"]["last_subject"] == "高等数学"
    assert len(snap["history"]) < 10


def test_study_plan_three_stage_workflow_endpoint_and_isolation(client: TestClient) -> None:
    """验证 3 阶段个性化复习计划 Workflow 接口全链路执行、阶段耗时与多用户隔离。"""
    headers_a = register_and_login(client, "wf_user_a", role="student")
    headers_b = register_and_login(client, "wf_user_b", role="student")
    _create_question(
        client,
        headers_a,
        "高等数学",
        "求极限 lim(x->0) (sin x - x) / x^3，使用洛必达法则与泰勒公式化简。",
    )
    _create_question(
        client,
        headers_a,
        "数据结构",
        "Dijkstra 算法在存在负权边时为何失效？请分析贪心选择性质。",
    )

    res_a = client.post(
        "/api/v1/agent/workflows/study-plan",
        headers=headers_a,
        json={"subject": "", "limit": 5},
    )
    assert res_a.status_code == 200
    data_a = res_a.json()["data"]
    assert data_a["workflow_name"] == "smart_daily_study_plan"
    assert len(data_a["stages"]) == 3
    assert [s["tool"] for s in data_a["stages"]] == [
        "recall_due_reviews",
        "diagnose_question_knowledge",
        "get_learning_overview",
    ]
    assert len(data_a["action_items"]) == 2
    assert data_a["estimated_minutes"] > 0
    assert len(data_a["citations"]) == 2

    # User B 无个人错题时不得看到 User A 的复习计划条目（严格隔离）
    res_b = client.post(
        "/api/v1/agent/workflows/study-plan",
        headers=headers_b,
        json={"subject": "", "limit": 5},
    )
    assert res_b.status_code == 200
    assert res_b.json()["data"]["action_items"] == []


def _make_sample_png_bytes(color: tuple[int, int, int] = (37, 99, 235)) -> bytes:
    """生成用于端到端测试的合法 PNG 字节流。"""
    img = PilImage.new("RGB", (120, 60), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_multimodal_question_cards_realtime_sync_and_hmac_access(client: TestClient) -> None:
    """验证多模态原题图片上传、AI Agent/Workflow 实时图文卡片同步、HMAC 签名防伪与跨用户隔离。"""
    headers_a = register_and_login(client, "mm_card_user_a", role="student")
    headers_b = register_and_login(client, "mm_card_user_b", role="student")

    # 1. 创建第一道高数错题并上传原题图片
    q1 = _create_question(
        client,
        headers_a,
        "高等数学",
        "求定积分 int_0^1 x * e^x dx，使用分部积分法计算。",
    )
    up1 = client.post(
        f"/api/v1/questions/{q1}/image",
        headers=headers_a,
        files={"file": ("crop_q1.png", _make_sample_png_bytes((20, 120, 220)), "image/png")},
    )
    assert up1.status_code == 200
    signed_url_1 = up1.json()["data"]["source_img_url"]
    assert signed_url_1 and "exp=" in signed_url_1 and "sig=" in signed_url_1

    # 2. 跨用户 IDOR 防护：User B 企图覆盖 User A 错题图片必须 403 拒绝
    idor_up = client.post(
        f"/api/v1/questions/{q1}/image",
        headers=headers_b,
        files={"file": ("hack.png", _make_sample_png_bytes((255, 0, 0)), "image/png")},
    )
    assert idor_up.status_code == 403

    # 3. 立即通过 AI Agent 检索错题，验证 question_cards 带出真实可访问的 HMAC 签名原图
    chat1 = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "帮我检索高等数学分部积分法相关错题", "session_id": "mm-sync-sess"},
    )
    assert chat1.status_code == 200
    d1 = chat1.json()["data"]
    cards1 = d1.get("question_cards") or []
    assert len(cards1) >= 1
    c1 = next((c for c in cards1 if c["question_id"] == q1), None)
    assert c1 is not None
    assert c1["has_image"] is True
    assert c1["source_img_url"] and "sig=" in c1["source_img_url"]

    # 验证返回的 HMAC 签名图片 URL 可直接访问获取真实 PNG，且篡改签名会被拒
    img_resp = client.get(c1["source_img_url"])
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"].startswith("image/")
    tampered_url = c1["source_img_url"] + "0"
    assert client.get(tampered_url).status_code == 401

    # 4. 动态新增第二道错题并绑定新原题图片，验证无需重建缓存即可在 Agent 泛查与 Workflow 中实时同步出图
    q2 = _create_question(
        client,
        headers_a,
        "数据结构",
        "二叉搜索树中序遍历与平衡旋转调整过程图示。",
    )
    up2 = client.post(
        f"/api/v1/questions/{q2}/image",
        headers=headers_a,
        files={"file": ("crop_q2.png", _make_sample_png_bytes((16, 185, 129)), "image/png")},
    )
    assert up2.status_code == 200

    chat_all = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "展示我错题本里最新的带图错题", "session_id": "mm-sync-sess"},
    )
    assert chat_all.status_code == 200
    cards_all = chat_all.json()["data"].get("question_cards") or []
    card_ids = {c["question_id"] for c in cards_all}
    assert q2 in card_ids
    c2 = next(c for c in cards_all if c["question_id"] == q2)
    assert c2["has_image"] is True and c2["source_img_url"]

    wf = client.post(
        "/api/v1/agent/workflows/study-plan",
        headers=headers_a,
        json={"subject": "", "limit": 5},
    )
    assert wf.status_code == 200
    wf_items = wf.json()["data"]["action_items"]
    wf_q2 = next((it for it in wf_items if it["question_id"] == q2), None)
    assert wf_q2 is not None
    assert wf_q2["has_image"] is True
    assert wf_q2["source_img_url"] and "sig=" in wf_q2["source_img_url"]

    # 5. User B 检索不得看到 User A 的任何原题图片卡片
    chat_b = client.post(
        "/api/v1/agent/chat",
        headers=headers_b,
        json={"query": "展示我错题本里最新的带图错题", "session_id": "mm-sync-sess"},
    )
    assert chat_b.status_code == 200
    assert chat_b.json()["data"].get("question_cards") == []


def test_agent_memory_purge_stale_guard_and_display_mode(client: TestClient) -> None:
    """验证 display_mode 三态协议、purge_question 跨用户隔离精准抹除与绕过接口直删 DB 纵深防线。"""
    headers_a = register_and_login(client, "lc_purge_user_a", role="student")
    headers_b = register_and_login(client, "lc_purge_user_b", role="student")

    q1 = _create_question(
        client,
        headers_a,
        "高等数学",
        "求极限 lim(x->0) (e^x - 1 - x) / x^2，结合洛必达法则与泰勒公式求解。",
    )
    qb = _create_question(
        client,
        headers_b,
        "英语",
        "User B 专属英语错题：独立主格结构与非谓语动词逻辑主语辨析。",
    )

    shared_sid = "dm-shared-session"
    # 1. display_mode 三态覆盖：search_wrong_questions -> cards_only
    search_a = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "帮我检索高等数学里洛必达法则相关错题", "session_id": shared_sid},
    )
    assert search_a.status_code == 200
    d_search = search_a.json()["data"]
    assert d_search["steps"][0]["tool"] == "search_wrong_questions"
    assert d_search["display_mode"] == "cards_only"
    assert len(d_search["question_cards"]) >= 1
    assert any(c["question_id"] == q1 for c in d_search["question_cards"])

    # diagnose_question_knowledge 带多轮源题卡片 -> cards_with_analysis
    diag_a = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "诊断一下刚才第一题的考点和最优解法", "session_id": shared_sid},
    )
    assert diag_a.status_code == 200
    d_diag = diag_a.json()["data"]
    assert d_diag["steps"][0]["tool"] == "diagnose_question_knowledge"
    assert d_diag["display_mode"] == "cards_with_analysis"
    assert len(d_diag["question_cards"]) >= 1
    assert any(c["question_id"] == q1 for c in d_diag["question_cards"])

    # recall_due_reviews 命中错题 -> cards_only
    review_a = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "今天到期的错题有哪些", "session_id": "dm-review-session"},
    )
    assert review_a.status_code == 200
    d_review = review_a.json()["data"]
    assert d_review["steps"][0]["tool"] == "recall_due_reviews"
    assert d_review["display_mode"] == "cards_only"
    assert len(d_review["question_cards"]) >= 1

    # get_learning_overview 无卡片 -> text_only
    overview_a = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "统计我近30天的学情和薄弱点", "session_id": "dm-overview-session"},
    )
    assert overview_a.status_code == 200
    d_overview = overview_a.json()["data"]
    assert d_overview["steps"][0]["tool"] == "get_learning_overview"
    assert d_overview["display_mode"] == "text_only"
    assert d_overview["question_cards"] == []

    # find_similar_wrong_questions 命中同类题卡片 -> cards_only
    q1_sim = _create_question(
        client,
        headers_a,
        "高等数学",
        "求极限 lim(x->0) (e^x - 1 - x) / (x^2 * cos x)，利用泰勒公式与洛必达法则计算。",
    )
    sim_a = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": f"帮我找错题 ID={q1} 的同类题", "session_id": "dm-similar-session"},
    )
    assert sim_a.status_code == 200
    d_sim = sim_a.json()["data"]
    assert d_sim["steps"][0]["tool"] == "find_similar_wrong_questions"
    assert d_sim["display_mode"] == "cards_only"
    assert any(c["question_id"] == q1_sim for c in d_sim["question_cards"])

    # online 模式命中错题卡片 -> cards_with_analysis
    class _DisplayModeFakeLLM:
        def __init__(self) -> None:
            self.call_idx = 0

        def bind_tools(self, tools: list[Any]) -> "_DisplayModeFakeLLM":
            return self

        def invoke(self, messages: list[Any]) -> AIMessage:
            self.call_idx += 1
            if self.call_idx == 1:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "search_wrong_questions",
                            "args": {"query": "洛必达法则", "subject": "高等数学", "top_k": 3},
                            "id": "call_dm_online",
                        }
                    ],
                )
            return AIMessage(content="在线模式已召回洛必达法则错题并给出分析。")

    online_agent = WrongbookLangChainAgent(
        registry=AgentToolRegistry(),
        memory_store=SessionMemoryStore(),
    )
    with SessionLocal() as db:
        user_a_obj = db.scalar(select(User).where(User.username == "lc_purge_user_a"))
        assert user_a_obj is not None
        d_online = online_agent.run(
            db=db,
            user=user_a_obj,
            query="帮我分析洛必达法则错题",
            session_id="dm-online-session",
            mode="online",
            llm_override=_DisplayModeFakeLLM(),
        )
    assert d_online["mode"] == "online"
    assert d_online["display_mode"] == "cards_with_analysis"
    assert any(c["question_id"] == q1 for c in d_online["question_cards"])

    # 2. 跨用户记忆清除隔离：User B 使用同名 session_id 检索自己的错题
    search_b = client.post(
        "/api/v1/agent/chat",
        headers=headers_b,
        json={"query": "帮我检索英语独立主格相关错题", "session_id": shared_sid},
    )
    assert search_b.status_code == 200
    assert qb in search_b.json()["data"]["memory_snapshot"]["entities"]["last_question_ids"]

    with SessionLocal() as db:
        user_a = db.scalar(select(User).where(User.username == "lc_purge_user_a"))
        user_b = db.scalar(select(User).where(User.username == "lc_purge_user_b"))
        assert user_a is not None and user_b is not None
        user_a_id = user_a.id
        tenant_a = get_user_tenant_id(user_a)

    # 向 User A 同名会话注入摘要片段，验证精确剔除命中片段并保留无关片段（含 #q10 防前缀误伤）
    mem_a_shared = agent_memory_store.get_or_create(tenant_a, user_a_id, shared_sid)
    with agent_memory_store._lock:
        mem_a_shared.summary_text = (
            f"问:旧问题 -> 答:保留摘要片段 #{q1}0；问:检索错题 -> 答:命中 [ID={q1}] 极限题"
        )
        # 同时写入字符串键，验证兼容 int/str 键清理
        mem_a_shared.entities["last_question_stems"][str(q1)] = "字符串键兼容测试题干"
        mem_a_shared.entities["last_question_subjects"][str(q1)] = "高等数学"

    purged_count = agent_memory_store.purge_question(user_a_id, q1)
    assert purged_count >= 1

    # 验证 User A 会话记忆中的 q1 已被彻底清除
    snap_a = client.get(f"/api/v1/agent/sessions/{shared_sid}/memory", headers=headers_a).json()["data"]
    assert q1 not in snap_a["entities"]["last_question_ids"]
    assert all(f"[ID={q1}]" not in msg["content"] for msg in snap_a["history"])
    assert f"[ID={q1}]" not in snap_a["context_window"]["summary_text"]
    assert f"保留摘要片段 #{q1}0" in snap_a["context_window"]["summary_text"]
    assert q1 not in mem_a_shared.entities["last_question_stems"]
    assert str(q1) not in mem_a_shared.entities["last_question_stems"]
    assert q1 not in mem_a_shared.entities["last_question_subjects"]
    assert str(q1) not in mem_a_shared.entities["last_question_subjects"]

    # 验证 User B 同名 session_id 的会话记忆完好无损
    snap_b = client.get(f"/api/v1/agent/sessions/{shared_sid}/memory", headers=headers_b).json()["data"]
    assert qb in snap_b["entities"]["last_question_ids"]
    assert len(snap_b["history"]) >= 2

    # 3. 绕过接口直删 DB 时的纵深防线
    q2 = _create_question(
        client,
        headers_a,
        "大学物理",
        "刚体转动惯量平行轴定理推导与定轴转动动力学方程计算。",
    )
    stale_sid = "stale-db-delete-session"
    hit_q2 = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "帮我检索大学物理转动惯量相关错题", "session_id": stale_sid},
    )
    assert hit_q2.status_code == 200
    d_q2 = hit_q2.json()["data"]
    assert q2 in d_q2["memory_snapshot"]["entities"]["last_question_ids"]
    assert any(c["question_id"] == q2 for c in d_q2["question_cards"])

    # 直接在 SQLAlchemy Session 中物理删除 q2（绕过 HTTP 删除接口与 purge_question）
    with SessionLocal() as db:
        row_q2 = db.get(WrongQuestion, q2)
        assert row_q2 is not None
        db.delete(row_q2)
        db.commit()

    # 同一会话立即追问，Agent 不得将已删 q2 塞回 last_question_ids 或 question_cards
    follow_up = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "诊断刚才第一题的考点和最优解法", "session_id": stale_sid},
    )
    assert follow_up.status_code == 200
    d_follow = follow_up.json()["data"]
    assert q2 not in d_follow["memory_snapshot"]["entities"]["last_question_ids"]
    assert all(c["question_id"] != q2 for c in d_follow["question_cards"])

    mem_stale = agent_memory_store.get_or_create(tenant_a, user_a_id, stale_sid)
    assert q2 not in mem_stale.entities["last_question_stems"]
    assert str(q2) not in mem_stale.entities["last_question_stems"]
    assert q2 not in mem_stale.entities["last_question_subjects"]
    assert str(q2) not in mem_stale.entities["last_question_subjects"]


def test_agent_purge_bare_id_and_concurrent_tombstone_guard() -> None:
    """验证无方括号 ID={qid} 抹除（防 ID=70/MYID=7 误伤）及并发 purge 与 append_turn 间的墓碑防复活。"""
    from langchain_core.messages import HumanMessage

    store = SessionMemoryStore()
    tenant, uid, sid = "default", 101, "fix-round-1-sid"

    # 1. 写入 find_similar_wrong_questions 样式的无方括号 ID=7 历史消息与易混干扰项
    store.append_turn(
        tenant_id=tenant,
        user_id=uid,
        session_id=sid,
        user_msg=HumanMessage(content="找刚才第一题的同类题"),
        ai_msg=AIMessage(content="已基于错题 ID=7（高等数学）通过 TF-IDF 召回 1 道举一反三同类题："),
        entity_updates={
            "last_question_ids": [7, 70],
            "last_question_stems": {7: "已删除极限原题", 70: "存活积分题"},
            "last_question_subjects": {7: "高等数学", 70: "高等数学"},
        },
    )
    store.append_turn(
        tenant_id=tenant,
        user_id=uid,
        session_id=sid,
        user_msg=HumanMessage(content="查干扰编号"),
        ai_msg=AIMessage(content="已基于错题 ID=70 与 MYID=7（高等数学）通过 TF-IDF 召回。"),
    )
    mem = store.get_or_create(tenant, uid, sid)
    with store._lock:
        mem.summary_text = (
            "问:找同类题 -> 答:已基于错题 ID=7（高等数学）召回；"
            "问:查70 -> 答:已基于错题 ID=70 召回；"
            "问:干扰 -> 答:MYID=7 保留"
        )

    assert store.purge_question(uid, 7) == 1
    snap_after_purge = store.get_snapshot(tenant, uid, sid)
    assert snap_after_purge["entities"]["last_question_ids"] == [70]
    assert len(snap_after_purge["history"]) == 2
    assert "ID=70" in snap_after_purge["history"][1]["content"]
    assert "MYID=7" in snap_after_purge["history"][1]["content"]
    summary_after = snap_after_purge["context_window"]["summary_text"]
    assert "ID=7（" not in summary_after
    assert "ID=70" in summary_after
    assert "MYID=7" in summary_after

    # 2. 并发交错窗口 A：旧快照已有 qid=11 与 qid=12，锁外工具执行期间 purge_question(uid, 11)
    race_sid = "fix-round-1-race-sid"
    store.append_turn(
        tenant_id=tenant,
        user_id=uid,
        session_id=race_sid,
        user_msg=HumanMessage(content="首轮检索"),
        ai_msg=AIMessage(content="命中 11 与 12"),
        entity_updates={
            "last_question_ids": [11, 12],
            "last_question_stems": {11: "待删除题11", 12: "存活题12"},
            "last_question_subjects": {11: "高等数学", 12: "数据结构"},
        },
    )
    race_mem = store.get_or_create(tenant, uid, race_sid)
    assert store.purge_question(uid, 11) == 1

    # 模拟线程 A 在 purge_question 之后才用旧快照执行 append_turn 回写
    snap_race = store.append_turn(
        tenant_id=tenant,
        user_id=uid,
        session_id=race_sid,
        user_msg=HumanMessage(content="并发查询"),
        ai_msg=AIMessage(content="并发工具返回结果"),
        entity_updates={
            "last_question_ids": [11, "11", 12],
            "last_question_stems": {11: "复活题11", "11": "复活字符串键11", 12: "存活题12"},
            "last_question_subjects": {11: "高等数学", "11": "高等数学", 12: "数据结构"},
        },
    )
    assert snap_race["entities"]["last_question_ids"] == [12]
    assert 11 not in race_mem.entities["last_question_stems"]
    assert "11" not in race_mem.entities["last_question_stems"]
    assert 11 not in race_mem.entities["last_question_subjects"]
    assert "11" not in race_mem.entities["last_question_subjects"]
    assert race_mem.entities["last_question_stems"][12] == "存活题12"
    assert race_mem.entities["last_question_subjects"][12] == "数据结构"

    # 3. 并发交错窗口 B：会话刚创建尚未写入 qid=13，purge_question 先到达（affected=0），随后 append_turn 不得复活 13
    fresh_sid = "fix-round-1-fresh-sid"
    fresh_mem = store.get_or_create(tenant, uid, fresh_sid)
    assert store.purge_question(uid, 13) == 0
    snap_fresh = store.append_turn(
        tenant_id=tenant,
        user_id=uid,
        session_id=fresh_sid,
        user_msg=HumanMessage(content="首轮并发查询"),
        ai_msg=AIMessage(content="工具返回 13 与 14"),
        entity_updates={
            "last_question_ids": [13, 14],
            "last_question_stems": {13: "刚被删的13", 14: "存活的14"},
            "last_question_subjects": {13: "大学物理", 14: "英语"},
        },
    )
    assert snap_fresh["entities"]["last_question_ids"] == [14]
    assert 13 not in fresh_mem.entities["last_question_stems"]
    assert 13 not in fresh_mem.entities["last_question_subjects"]
    assert fresh_mem.entities["last_question_stems"][14] == "存活的14"


def _seed_user_headers(username: str, role: str = "student") -> dict[str, str]:
    """直接写入测试用户并签发 Bearer Token，避免叠加占用全套测试共用的 auth_register 30/60s 限流桶。"""
    from app.core.security import create_access_token, hash_password

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == username))
        if user is None:
            user = User(
                username=username,
                password_hash=hash_password("pass123456"),
                display_name=username,
                role=role,
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        token = create_access_token(user_id=user.id, username=user.username, role=user.role)
    return {"Authorization": f"Bearer {token}"}


def test_hard_delete_purges_db_disk_orphan_image_and_agent_memory(client: TestClient) -> None:
    """验证 DELETE /api/v1/questions/{id} 四层联动硬删除与共享 OCR 图片防误删。"""
    headers_a = _seed_user_headers("lc_hard_del_user_a", role="student")
    headers_b = _seed_user_headers("lc_hard_del_user_b", role="student")

    # 1. 独占原图四层彻底删除（DB + 磁盘独占原图 + Agent 记忆 + 缓存）
    q_solo = _create_question(
        client,
        headers_a,
        "高等数学",
        "求解反常积分 int_1^{+inf} 1 / x^2 dx 并判断其敛散性。",
    )
    up_solo = client.post(
        f"/api/v1/questions/{q_solo}/image",
        headers=headers_a,
        files={"file": ("solo_crop.png", _make_sample_png_bytes((37, 99, 235)), "image/png")},
    )
    assert up_solo.status_code == 200
    signed_url = up_solo.json()["data"]["source_img_url"]
    assert signed_url and "sig=" in signed_url
    assert client.get(signed_url).status_code == 200

    # 跨用户越权删除防护：User B 尝试删除 User A 的错题必须返回 403
    idor_del = client.delete(f"/api/v1/questions/{q_solo}", headers=headers_b)
    assert idor_del.status_code == 403
    assert client.get(signed_url).status_code == 200

    # 在会话 hard-del-sess 中检索并命中 q_solo，确认进入 question_cards 与 last_question_ids
    sid = "hard-del-sess"
    hit_solo = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "展示我错题本里最新的带图错题", "session_id": sid},
    )
    assert hit_solo.status_code == 200
    d_hit = hit_solo.json()["data"]
    assert any(c["question_id"] == q_solo for c in d_hit["question_cards"])
    assert q_solo in d_hit["memory_snapshot"]["entities"]["last_question_ids"]

    # 执行彻底物理硬删除（permanent=true）
    del_solo = client.delete(f"/api/v1/questions/{q_solo}?permanent=true", headers=headers_a)
    assert del_solo.status_code == 200
    assert del_solo.json()["data"]["deleted_id"] == q_solo

    # 数据库记录已物理删除
    with SessionLocal() as db:
        assert db.get(WrongQuestion, q_solo) is None

    # 独占原图已从磁盘物理删除
    assert client.get(signed_url).status_code == 404

    # Agent 会话记忆中的 q_solo 已被彻底清除
    mem_after_del = client.get(f"/api/v1/agent/sessions/{sid}/memory", headers=headers_a)
    assert mem_after_del.status_code == 200
    assert q_solo not in mem_after_del.json()["data"]["entities"]["last_question_ids"]

    # 同一会话再次检索与追问第一题均不得复活 q_solo
    search_after = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "展示我错题本里最新的带图错题", "session_id": sid},
    )
    assert search_after.status_code == 200
    assert all(c["question_id"] != q_solo for c in search_after.json()["data"]["question_cards"])

    follow_after = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "诊断刚才第一题的考点和最优解法", "session_id": sid},
    )
    assert follow_after.status_code == 200
    d_follow = follow_after.json()["data"]
    assert all(c["question_id"] != q_solo for c in d_follow["question_cards"])
    assert q_solo not in d_follow["memory_snapshot"]["entities"]["last_question_ids"]

    # 2. 共享图片引用防误删（OcrTask 仍引用同一 cropped_img_url）
    storage = get_storage()
    _, paper_img_url = storage.save_bytes("papers", _make_sample_png_bytes((240, 240, 240)), ext=".png")
    _, shared_crop_url = storage.save_bytes("crops", _make_sample_png_bytes((220, 38, 38)), ext=".png")

    with SessionLocal() as db:
        user_a = db.scalar(select(User).where(User.username == "lc_hard_del_user_a"))
        assert user_a is not None
        paper = ExamPaper(
            user_id=user_a.id,
            title="硬删除共享图测试卷",
            subject="数据结构",
            file_url=paper_img_url,
            file_type="image",
            page_count=1,
            pages_json=[{"page_no": 1, "img_url": paper_img_url, "width": 120, "height": 60}],
            status="READY",
        )
        db.add(paper)
        db.flush()
        task = OcrTask(
            user_id=user_a.id,
            paper_id=paper.id,
            page_no=1,
            crop_box_json={"x": 0.1, "y": 0.1, "w": 0.6, "h": 0.3},
            cropped_img_url=shared_crop_url,
            status="SUCCESS",
        )
        db.add(task)
        db.commit()
        db.refresh(task)
        task_id = task.id

    create_shared = client.post(
        "/api/v1/questions",
        headers=headers_a,
        json={
            "task_id": task_id,
            "subject": "数据结构",
            "question_type": "calculation",
            "stem_text": "验证红黑树插入修复旋转过程及其黑高不变性。",
            "answer_text": "参考解析",
            "error_reason": "concept_unclear",
            "ignore_duplicate": True,
        },
    )
    assert create_shared.status_code == 200
    q_shared_data = create_shared.json()["data"]["question"]
    q_shared = int(q_shared_data["id"])
    shared_signed_url = q_shared_data["source_img_url"]
    assert shared_signed_url and "sig=" in shared_signed_url
    assert client.get(shared_signed_url).status_code == 200

    # 验证删除后新建并复用 id 的场景独立在 test_same_session_sqlite_id_reuse_after_delete 中覆盖
    shared_sid = "hard-del-shared-sess"
    # 先让 q_shared 进入会话记忆
    hit_shared = client.post(
        "/api/v1/agent/chat",
        headers=headers_a,
        json={"query": "展示我错题本里最新的带图错题", "session_id": shared_sid},
    )
    assert hit_shared.status_code == 200
    assert q_shared in hit_shared.json()["data"]["memory_snapshot"]["entities"]["last_question_ids"]

    # 删除 q_shared，断言 DB 与记忆已清除，但共享磁盘原图必须保留（200）
    del_shared = client.delete(f"/api/v1/questions/{q_shared}?permanent=true", headers=headers_a)
    assert del_shared.status_code == 200
    assert del_shared.json()["data"]["deleted_id"] == q_shared

    with SessionLocal() as db:
        assert db.get(WrongQuestion, q_shared) is None

    mem_after_shared = client.get(f"/api/v1/agent/sessions/{shared_sid}/memory", headers=headers_a)
    assert mem_after_shared.status_code == 200
    assert q_shared not in mem_after_shared.json()["data"]["entities"]["last_question_ids"]

    assert client.get(shared_signed_url).status_code == 200


def test_same_session_sqlite_id_reuse_after_delete(client: TestClient) -> None:
    """验证同会话删尾题后 SQLite 复用相同主键新建错题时，序号作用域墓碑不会误杀新错题。"""
    headers = register_and_login(client, "lc_id_reuse_user", role="student")
    sid = "same-session-id-reuse"

    # 1. 创建末尾错题 q_tail 并在会话中检索命中
    q_tail = _create_question(
        client,
        headers,
        "高等数学",
        "旧尾题：利用洛必达法则求极限 lim(x->0) (sin x - x) / x^3。",
    )
    hit_old = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "帮我检索高等数学洛必达法则相关错题", "session_id": sid},
    )
    assert hit_old.status_code == 200
    d_old = hit_old.json()["data"]
    assert q_tail in d_old["memory_snapshot"]["entities"]["last_question_ids"]
    assert any(c["question_id"] == q_tail for c in d_old["question_cards"])

    # 2. 彻底物理删除 q_tail，触发当前会话写入墓碑并释放末尾主键供 SQLite 复用验证
    del_resp = client.delete(f"/api/v1/questions/{q_tail}?permanent=true", headers=headers)
    assert del_resp.status_code == 200
    assert del_resp.json()["data"]["deleted_id"] == q_tail

    # 3. 立刻新建一道完全不同的错题，确认 SQLite 复用了相同的末尾主键 id
    q_new = _create_question(
        client,
        headers,
        "线性代数",
        "新复用题：求三阶实对称矩阵特征值与特征向量并正交对角化。",
    )
    assert q_new == q_tail, f"预期 SQLite 复用末尾主键 {q_tail}，实际分配了 {q_new}"

    # 4. 同会话检索新题，不得被旧墓碑误杀过滤
    hit_new = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "帮我检索线性代数特征值正交对角化相关错题", "session_id": sid},
    )
    assert hit_new.status_code == 200
    d_new = hit_new.json()["data"]
    assert q_new in d_new["memory_snapshot"]["entities"]["last_question_ids"]
    new_cards = [c for c in d_new["question_cards"] if c["question_id"] == q_new]
    assert len(new_cards) == 1
    assert "特征值" in new_cards[0]["stem_text"]

    # 5. 同会话立即追问“诊断刚才第一题的考点和最优解法”，必须成功命中新题
    follow_up = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "诊断刚才第一题的考点和最优解法", "session_id": sid},
    )
    assert follow_up.status_code == 200
    d_follow = follow_up.json()["data"]
    assert d_follow["used_memory"] is True
    assert d_follow["steps"][0]["tool"] == "diagnose_question_knowledge"
    assert "特征值" in d_follow["steps"][0]["args"]["stem_text"]
    assert "洛必达" not in d_follow["steps"][0]["args"]["stem_text"]
    assert q_new in d_follow["memory_snapshot"]["entities"]["last_question_ids"]
    assert any(c["question_id"] == q_new and "特征值" in c["stem_text"] for c in d_follow["question_cards"])


def test_browse_latest_image_questions_not_hijacked_by_stopwords(client: TestClient) -> None:
    """验证“展示最新带图错题”不被中文停用词“的”截胡，且真实语义检索仍精准排除无关题。"""
    headers = _seed_user_headers("lc_browse_latest_img_user", role="student")

    def _upload_img(qid: int, color: tuple[int, int, int]) -> None:
        up = client.post(
            f"/api/v1/questions/{qid}/image",
            headers=headers,
            files={"file": (f"q_{qid}.png", _make_sample_png_bytes(color), "image/png")},
        )
        assert up.status_code == 200

    # 1. 依次创建 6 道带图错题：仅前 2 道旧题干含中文“的”字，后 4 道最新题干完全不含“的”字
    old_stems_with_de = [
        ("高等数学", "求从小到大的定积分排序比较区间贡献"),
        ("线性代数", "求带参数矩阵的秩并判断线性相关性"),
    ]
    new_stems_without_de = [
        ("高等数学", "计算反常积分 int_0^inf dx/(1+x^2)"),
        ("数据结构", "演示红黑树插入后左旋右旋平衡调整步骤"),
        ("大学物理", "推导均匀圆盘绕边缘轴平行轴定理转动惯量"),
        ("高等数学", "计算极限 lim(x->0) (sin x - x)/x^3，应用洛必达法则与泰勒公式"),
    ]

    old_ids: list[int] = []
    for idx, (subject, stem) in enumerate(old_stems_with_de):
        qid = _create_question(client, headers, subject, stem)
        _upload_img(qid, (30 + idx * 20, 80, 180))
        old_ids.append(qid)

    new_ids: list[int] = []
    for idx, (subject, stem) in enumerate(new_stems_without_de):
        qid = _create_question(client, headers, subject, stem)
        _upload_img(qid, (20, 140 + idx * 20, 120))
        new_ids.append(qid)

    target_lhopital_id = new_ids[-1]

    # 外加 1 道最新的纯文字无图错题
    latest_text_only_id = _create_question(
        client,
        headers,
        "英语",
        "纯文字最新错题：辨析独立主格结构与分词状语用法",
    )

    # 2. 泛浏览提问“展示我错题本里最新的带图错题”（默认 top_k=5）
    browse_resp = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "展示我错题本里最新的带图错题", "session_id": "browse-latest-img-sess"},
    )
    assert browse_resp.status_code == 200
    d_browse = browse_resp.json()["data"]
    cards = d_browse.get("question_cards") or []
    card_ids = [c["question_id"] for c in cards]

    # 3. 核心断言：卡片直出、精确 5 道、全带图、严格按最新倒序（前 4 道必须为最新不含“的”的带图题）
    assert d_browse["display_mode"] == "cards_only"
    assert len(cards) == 5, f"预期返回 5 道带图错题，实际返回 {len(cards)} 道：{card_ids}"
    assert all(c["has_image"] is True for c in cards)
    assert latest_text_only_id not in card_ids
    assert card_ids[:4] == list(reversed(new_ids)), (
        f"预期前 4 道为最新不含“的”的带图错题倒序 {list(reversed(new_ids))}，实际为 {card_ids[:4]}"
    )
    assert card_ids[4] == old_ids[-1]

    # 4. 真实语义检索不受影响：精准命中洛必达法则与泰勒公式错题，不被无关含“的”旧题干扰
    sem_resp = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "检索包含洛必达法则与泰勒公式的错题", "session_id": "semantic-precision-sess"},
    )
    assert sem_resp.status_code == 200
    d_sem = sem_resp.json()["data"]
    sem_cards = d_sem.get("question_cards") or []
    sem_ids = [c["question_id"] for c in sem_cards]
    assert target_lhopital_id in sem_ids
    assert all(oid not in sem_ids for oid in old_ids), (
        f"语义检索不应被无关含“的”旧题 {old_ids} 干扰，实际返回 {sem_ids}"
    )


def test_vector_index_review_fixes_stopwords_intent_and_boundaries(client: TestClient) -> None:
    """覆盖 Fix Round 1：学科核心字保留、诊断禁用浏览意图路由、泛浏览切词边界与空图集返回空列表。"""
    from app.services.vector_index import _tokenize_mixed, local_vector_index

    # 1. [Important #1] _CN_STOPWORDS 不得误杀学科复合术语核心区分字；“二叉树与图”保留单字“图”
    term_tokens = _tokenize_mixed("上确界 下确界 上三角矩阵 下三角矩阵 中值定理 有界 逻辑与 过拟合 和差化积")
    for required_char in ("上", "下", "中", "有", "与", "过", "和"):
        assert required_char in term_tokens, f"停用词过滤误杀核心区分字 {required_char!r}：{term_tokens}"
    assert "图" in _tokenize_mixed("二叉树与图")

    # 准备测试用户与多学科样本（含图论、JPEG 图片算法纯文字题、以及带图高数/物理题）
    headers_img = _seed_user_headers("lc_fix1_img_user", role="student")
    headers_no_img = _seed_user_headers("lc_fix1_no_img_user", role="student")

    def _upload_img(hdrs: dict[str, str], qid: int, color: tuple[int, int, int]) -> None:
        up = client.post(
            f"/api/v1/questions/{qid}/image",
            headers=hdrs,
            files={"file": (f"fix1_{qid}.png", _make_sample_png_bytes(color), "image/png")},
        )
        assert up.status_code == 200

    q_graph = _create_question(
        client,
        headers_img,
        "数据结构",
        "比较二叉树与图在遍历与连通性存储结构上的差异",
    )
    q_jpeg = _create_question(
        client,
        headers_img,
        "计算机网络",
        "分析 JPEG图片压缩算法 中离散余弦变换与量化表失真原理",
    )
    q_math_img_1 = _create_question(
        client,
        headers_img,
        "高等数学",
        "计算反常积分 int_0^inf exp(-x^2) dx",
    )
    _upload_img(headers_img, q_math_img_1, (10, 90, 200))
    q_math_img_2 = _create_question(
        client,
        headers_img,
        "高等数学",
        "应用夹逼准则求数列极限",
    )
    _upload_img(headers_img, q_math_img_2, (30, 120, 210))
    q_phy_img = _create_question(
        client,
        headers_img,
        "大学物理",
        "求解刚体绕定轴转动角动量守恒问题",
    )
    _upload_img(headers_img, q_phy_img, (40, 160, 130))

    # 无图用户仅有纯文字题，用于验证带图泛浏览必须返回空列表
    _create_question(
        client,
        headers_no_img,
        "高等数学",
        "纯文字高数题：验证单调有界准则存在极限",
    )

    with SessionLocal() as db:
        user_img = db.scalar(select(User).where(User.username == "lc_fix1_img_user"))
        assert user_img is not None

        # 语义检索“二叉树与图”不得丢失单字“图”或被误判为带图浏览
        graph_hits, _ = local_vector_index.search_user_questions(
            db=db,
            user_id=user_img.id,
            query="二叉树与图",
            subject="数据结构",
            top_k=3,
        )
        assert any(h["question_id"] == q_graph for h in graph_hits), f"未命中图论题：{graph_hits}"

        # 2. [Important #2] 诊断 RAG 传入含“图片”字样的纯文字题干时，不得被 want_images_only 误过滤
        diag_hits, _ = local_vector_index.search_user_questions(
            db=db,
            user_id=user_img.id,
            query="请诊断 JPEG图片压缩算法 量化步骤",
            subject="计算机网络",
            top_k=2,
            enable_intent_routing=False,
        )
        assert any(h["question_id"] == q_jpeg for h in diag_hits), (
            f"enable_intent_routing=False 不应过滤纯文字 JPEG 题：{diag_hits}"
        )

    # 通过真实诊断端点（ai-suggest 与 execute_mcp_diagnose_question）验证调用点已禁用浏览意图路由
    from app.mcp_server import execute_mcp_diagnose_question

    suggest_resp = client.post(
        "/api/v1/questions/ai-suggest",
        headers=headers_img,
        json={
            "subject": "计算机网络",
            "stem_text": "请说明 JPEG图片压缩算法 中的熵编码与量化损失",
            "mode": "offline",
        },
    )
    assert suggest_resp.status_code == 200
    hist_hits = suggest_resp.json()["data"]["rag_references"]["history_hits"]
    assert any(h["question_id"] == q_jpeg for h in hist_hits), (
        f"ai-suggest RAG 应命中纯文字 JPEG 历史错题：{hist_hits}"
    )

    with SessionLocal() as db:
        user_img = db.scalar(select(User).where(User.username == "lc_fix1_img_user"))
        assert user_img is not None
        mcp_diag = execute_mcp_diagnose_question(
            db=db,
            user=user_img,
            subject="计算机网络",
            stem_text="请分析 JPEG图片压缩算法 中的离散余弦变换原理",
        )
        mcp_hist = mcp_diag["rag_references"]["history_hits"]
        assert any(h["question_id"] == q_jpeg for h in mcp_hist), (
            f"execute_mcp_diagnose_question RAG 应命中纯文字 JPEG 历史错题：{mcp_hist}"
        )

        # 验证 want_latest=True 即使走 fallback 分支也按 (created_at, id) 倒序返回最新错题
        row_old = db.get(WrongQuestion, q_math_img_1)
        assert row_old is not None
        row_old.wrong_count = 99
        db.commit()
        fb_hits, _ = local_vector_index.search_user_questions(
            db=db,
            user_id=user_img.id,
            query="列出高数最近5道不存在的冷门术语量子拓扑带图错题",
            subject="高等数学",
            top_k=2,
        )
        assert [h["question_id"] for h in fb_hits] == [q_math_img_2, q_math_img_1]
        assert all(h["score"] == 0.15 for h in fb_hits)

    # 3. [Important #3 + Minor #1] 泛浏览边界词、错题本粘连隔离与无图空返回
    r_has_img = client.post(
        "/api/v1/agent/chat",
        headers=headers_img,
        json={"query": "查看有图错题", "session_id": "fix1-has-img"},
    )
    assert r_has_img.status_code == 200
    cards_has_img = r_has_img.json()["data"]["question_cards"]
    assert {c["question_id"] for c in cards_has_img} == {q_math_img_1, q_math_img_2, q_phy_img}
    assert all(c["has_image"] is True for c in cards_has_img)

    r_find_has_img = client.post(
        "/api/v1/agent/chat",
        headers=headers_img,
        json={"query": "帮我找有图的最新错题", "session_id": "fix1-find-has-img"},
    )
    assert r_find_has_img.status_code == 200
    cards_find_has_img = r_find_has_img.json()["data"]["question_cards"]
    assert [c["question_id"] for c in cards_find_has_img] == [q_phy_img, q_math_img_2, q_math_img_1]
    assert all(c["score"] == 1.0 for c in cards_find_has_img)

    r_math_5 = client.post(
        "/api/v1/agent/chat",
        headers=headers_img,
        json={"query": "列出高数最近5道带图错题", "session_id": "fix1-math-5"},
    )
    assert r_math_5.status_code == 200
    cards_math_5 = r_math_5.json()["data"]["question_cards"]
    assert [c["question_id"] for c in cards_math_5] == [q_math_img_2, q_math_img_1]
    assert all(c["score"] == 1.0 for c in cards_math_5)

    r_phy_orig = client.post(
        "/api/v1/agent/chat",
        headers=headers_img,
        json={"query": "查看物理错题本原图", "session_id": "fix1-phy-orig"},
    )
    assert r_phy_orig.status_code == 200
    cards_phy_orig = r_phy_orig.json()["data"]["question_cards"]
    assert [c["question_id"] for c in cards_phy_orig] == [q_phy_img]
    assert all(c["score"] == 1.0 for c in cards_phy_orig)

    # 无带图题用户发起带图浏览必须返回空列表
    r_empty = client.post(
        "/api/v1/agent/chat",
        headers=headers_no_img,
        json={"query": "查看有图错题", "session_id": "fix1-empty-img"},
    )
    assert r_empty.status_code == 200
    assert r_empty.json()["data"]["question_cards"] == []


def test_offline_greeting_and_chitchat_do_not_trigger_search(client: TestClient) -> None:
    """验证离线模式下问候/身份引导/致谢/闲聊直接自然回复，不触发错题检索且不破坏既有实体记忆。"""
    headers = register_and_login(client, "lc_chat_intent_user", role="student")
    # 故意录入题干包含“好”字的高数题，验证发“你好”绝不会撞字弹出该题
    q_math = _create_question(
        client,
        headers,
        "高等数学",
        "这道好题考察求极限 lim(x->0) (sin x - x) / x^3 与洛必达法则。",
    )
    q_ds = _create_question(
        client,
        headers,
        "数据结构",
        "分析 Dijkstra 算法在负权图下的失效原因。",
    )

    sid = "sess-chat-intent-1"
    # 1. 先检索建立实体记忆（last_subject=高等数学, last_question_ids=[q_math]）
    r_seed = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "洛必达", "session_id": sid},
    )
    assert r_seed.status_code == 200
    seed_data = r_seed.json()["data"]
    assert len(seed_data["steps"]) == 1
    assert seed_data["steps"][0]["tool"] == "search_wrong_questions"
    assert any(c["question_id"] == q_math for c in seed_data["question_cards"])

    # 2. 发送多种日常问候、身份询问、致谢与纯闲聊，均不得调用任何检索工具或弹出卡片
    for msg in ("你好", "在吗？", "你是谁", "你能做什么", "谢谢", "今天天气不错"):
        r_chat = client.post(
            "/api/v1/agent/chat",
            headers=headers,
            json={"query": msg, "session_id": sid},
        )
        assert r_chat.status_code == 200, f"msg={msg}"
        d = r_chat.json()["data"]
        assert d["steps"] == [], f"日常消息「{msg}」不应调用工具，实际：{d['steps']}"
        assert d["question_cards"] == [], f"日常消息「{msg}」不应弹出错题卡片"
        assert d["citations"] == []
        assert d["display_mode"] == "text_only"
        assert len(d["answer"]) >= 8
        # 既有实体记忆应保持完整不被闲聊清空
        assert d["memory_snapshot"]["entities"]["last_subject"] == "高等数学"
        assert q_math in d["memory_snapshot"]["entities"]["last_question_ids"]

    # 3. 极短专业考点词（如 Dijkstra）绝不能被误拦为闲聊，必须正常走向量检索
    r_ds = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "Dijkstra", "session_id": "sess-chat-intent-ds"},
    )
    assert r_ds.status_code == 200
    ds_data = r_ds.json()["data"]
    assert len(ds_data["steps"]) == 1
    assert ds_data["steps"][0]["tool"] == "search_wrong_questions"
    assert any(c["question_id"] == q_ds for c in ds_data["question_cards"])


def test_offline_count_parsing_chinese_and_singular(client: TestClient) -> None:
    """验证中文数字、单数指代与序数保护：最新那道=1、最新三道=3、第一题序数不误判及口语意图路由。"""
    headers = register_and_login(client, "lc_count_parse_user", role="student")
    qids: list[int] = []
    for idx in range(1, 6):
        qid = _create_question(
            client,
            headers,
            "高等数学",
            f"第 {idx} 道高数定积分与洛必达极限综合练习题 #{idx}。",
        )
        # 为每道题绑定一张原图，模拟带图错题本场景
        buf = io.BytesIO()
        PilImage.new("RGB", (60, 40), color=(240, 240, 255)).save(buf, format="PNG")
        up = client.post(
            f"/api/v1/questions/{qid}/image",
            headers=headers,
            files={"file": (f"q{idx}.png", buf.getvalue(), "image/png")},
        )
        assert up.status_code == 200
        qids.append(qid)

    # 1. “把我错题本里最新的那道错题发给我” -> 严格 top_k=1，仅返回最新的 1 张卡片
    r_one = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "把我错题本里最新的那道错题发给我", "session_id": "sess-cnt-1"},
    )
    assert r_one.status_code == 200
    d_one = r_one.json()["data"]
    assert d_one["steps"][0]["tool"] == "search_wrong_questions"
    assert d_one["steps"][0]["args"]["top_k"] == 1
    assert [c["question_id"] for c in d_one["question_cards"]] == [qids[-1]]
    assert d_one["display_mode"] == "cards_only"

    # 2. “给我最新三道带图错题” -> 严格 top_k=3，返回最新 3 张卡片
    r_three = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "给我最新三道带图错题", "session_id": "sess-cnt-3"},
    )
    assert r_three.status_code == 200
    d_three = r_three.json()["data"]
    assert d_three["steps"][0]["args"]["top_k"] == 3
    assert [c["question_id"] for c in d_three["question_cards"]] == [qids[-1], qids[-2], qids[-3]]

    # 3. “给我两道到期复习题” -> recall_due_reviews, limit=2
    r_due = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "给我两道到期复习题", "session_id": "sess-cnt-due"},
    )
    assert r_due.status_code == 200
    d_due = r_due.json()["data"]
    assert d_due["steps"][0]["tool"] == "recall_due_reviews"
    assert d_due["steps"][0]["args"]["limit"] == 2
    assert len(d_due["question_cards"]) == 2

    # 4. 序数指代“把刚才第一题的同类题找出来”不得把“第一题”误解析为 top_k=1（应保持默认 top_k=3）
    r_sim = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "把刚才第一题的同类题找出来", "session_id": "sess-cnt-3"},
    )
    assert r_sim.status_code == 200
    d_sim = r_sim.json()["data"]
    assert d_sim["steps"][0]["tool"] == "find_similar_wrong_questions"
    assert d_sim["steps"][0]["args"]["top_k"] == 3

    # 5. 自然口语“我有几道错题”应正确路由到 get_learning_overview
    r_cnt_overview = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "我有几道错题", "session_id": "sess-cnt-overview"},
    )
    assert r_cnt_overview.status_code == 200
    assert r_cnt_overview.json()["data"]["steps"][0]["tool"] == "get_learning_overview"


def test_offline_intent_no_false_chitchat_and_os_subject(client: TestClient) -> None:
    """回归 Important #2：验证“今天该学啥”可达、短考点词不被误拦为闲聊、OS 词边界识别及含通用词闲聊拦截。"""
    headers = register_and_login(client, "lc_fix_intent_user", role="student")
    _create_question(client, headers, "数据结构", "简述红黑树的五大性质与左旋右旋平衡调整。")
    _create_question(client, headers, "操作系统", "简述死锁的四个必要条件与银行家算法安全性检查。")

    # 1. “今天该学啥”/“今天该学什么”必须路由至 recall_due_reviews（绝不误判为 chitchat）
    for q in ("今天该学啥", "今天该学什么"):
        r = client.post("/api/v1/agent/chat", headers=headers, json={"query": q, "session_id": "sess-study-today"})
        assert r.status_code == 200
        steps = r.json()["data"]["steps"]
        assert len(steps) == 1 and steps[0]["tool"] == "recall_due_reviews", f"{q} 路由错误：{steps}"

    # 2. 高频极短专业考点词绝不可被误拦为 chitchat
    for topic in ("红黑树", "图论", "栈", "快排", "求导", "概率", "长难句", "牛顿第二定律"):
        r = client.post("/api/v1/agent/chat", headers=headers, json={"query": topic, "session_id": f"sess-t-{topic}"})
        assert r.status_code == 200
        steps = r.json()["data"]["steps"]
        assert len(steps) == 1 and steps[0]["tool"] == "search_wrong_questions", (
            f"真实短考点「{topic}」被误拦为闲聊：{r.json()['data']}"
        )

    # 3. 英文缩写 OS 识别为操作系统，但不误伤 cos / osi
    r_os = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "帮我查OS死锁错题", "session_id": "sess-os-1"},
    )
    assert r_os.status_code == 200
    assert r_os.json()["data"]["steps"][0]["args"]["subject"] == "操作系统"

    r_cos = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "求 cos x 的不定积分", "session_id": "sess-cos-1"},
    )
    assert r_cos.status_code == 200
    assert r_cos.json()["data"]["steps"][0]["args"]["subject"] != "操作系统"

    # 4. 明确闲聊句即使含规则通用词（如“比较”）仍应拦截为闲聊不搜题
    r_weather = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "今天天气比较冷", "session_id": "sess-weather-1"},
    )
    assert r_weather.status_code == 200
    assert r_weather.json()["data"]["steps"] == []


def test_similar_singular_ref_and_compound_chinese_counts(client: TestClient) -> None:
    """回归 Important #3：同类题指代“这道题/那道题”不截断 top_k=1，且支持十一~十九复合中文数字夹紧。"""
    headers = register_and_login(client, "lc_fix_count_user", role="student")
    _create_question(client, headers, "高等数学", "求极限 lim(x->0) (sin x - x) / x^3 洛必达法则。")

    sid = "sess-sim-ref-1"
    r_seed = client.post("/api/v1/agent/chat", headers=headers, json={"query": "洛必达", "session_id": sid})
    assert r_seed.status_code == 200

    # 1. “这道题/那道题的同类题”指代的是源题而非数量，应保持默认 top_k=3
    for q in ("帮我找刚才这道题的同类题", "帮我找那道题的相似题", "把这道错题的同类题找出来"):
        r = client.post("/api/v1/agent/chat", headers=headers, json={"query": q, "session_id": sid})
        assert r.status_code == 200
        step = r.json()["data"]["steps"][0]
        assert step["tool"] == "find_similar_wrong_questions"
        assert step["args"]["top_k"] == 3, f"「{q}」不应误截断为 1：{step['args']}"

    # 显式指定数量时仍尊重数量
    r_two = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "帮我找刚才这道题的两道同类题", "session_id": sid},
    )
    assert r_two.status_code == 200
    assert r_two.json()["data"]["steps"][0]["args"]["top_k"] == 2

    # 2. 复合中文数词（十一、十二、十五）正确解析并夹紧至工具上限
    r_12 = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "给我最新十二道错题", "session_id": "sess-cn-12"},
    )
    assert r_12.status_code == 200
    assert r_12.json()["data"]["steps"][0]["args"]["top_k"] == 10

    r_11 = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "给我最新十一道错题", "session_id": "sess-cn-11"},
    )
    assert r_11.status_code == 200
    assert r_11.json()["data"]["steps"][0]["args"]["top_k"] == 10

    r_15_due = client.post(
        "/api/v1/agent/chat",
        headers=headers,
        json={"query": "给我十五道到期复习题", "session_id": "sess-cn-15"},
    )
    assert r_15_due.status_code == 200
    assert r_15_due.json()["data"]["steps"][0]["args"]["limit"] == 15


