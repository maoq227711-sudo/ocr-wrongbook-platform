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

from app.infra.database import SessionLocal
from app.models.user import User
from app.services.langchain_agent import (
    AgentToolRegistry,
    SessionMemoryStore,
    WrongbookLangChainAgent,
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
    """运行 10 用例自动化 Agent 评测套件，锁定工具选择/参数提取/多轮记忆/无幻觉溯源 100% 达标。"""
    from benchmarks.eval_agent import run_agent_evaluation

    report = run_agent_evaluation()
    assert report["total_cases"] == 10
    assert report["tool_selection_accuracy"] == 1.0
    assert report["arg_extraction_accuracy"] == 1.0
    assert report["memory_consistency_rate"] == 1.0
    assert report["grounded_citation_rate"] == 1.0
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
