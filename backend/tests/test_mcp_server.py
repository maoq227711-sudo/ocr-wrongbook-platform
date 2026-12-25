"""标准 MCP（Model Context Protocol）Server/Client 双传输端到端回归与防越权测试。"""

import asyncio
import json
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from tests.conftest import register_and_login

BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_mcp_http_jsonrpc_full_lifecycle_and_idor_isolation(client: TestClient) -> None:
    """验证 HTTP JSON-RPC 2.0 MCP 接口全流程（鉴权、能力发现、工具调用、资源读取与防跨用户越权）。"""
    # 未携带 JWT 必须拦截 401
    unauth = client.post("/api/v1/mcp/rpc", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert unauth.status_code == 401

    headers_a = register_and_login(client, "mcp_stu_a", role="student")
    headers_b = register_and_login(client, "mcp_stu_b", role="student")

    # 学生 A 录入两道相关错题
    q1 = client.post(
        "/api/v1/questions",
        headers=headers_a,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "MCP_PRIVATE_A 计算对称区间定积分 int_{-1}^{1} (x^3 + |x|) / sqrt(1 + x^2) dx。",
            "answer_text": "奇偶性化简后凑微分",
            "error_reason": "concept_unclear",
            "note_text": "奇零偶倍",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    ).json()["data"]["question"]

    client.post(
        "/api/v1/questions",
        headers=headers_a,
        json={
            "subject": "高等数学",
            "question_type": "calculation",
            "stem_text": "MCP_PRIVATE_A_2 利用对称区间奇偶性化简定积分 int_{-2}^{2} |x| / sqrt(1 + x^2) dx。",
            "answer_text": "2 倍 [0,2] 凑微分",
            "error_reason": "calculation_error",
            "note_text": "注意系数 1/2",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )

    # 1. Manifest 与 initialize / tools/list
    manifest = client.get("/api/v1/mcp/manifest", headers=headers_a)
    assert manifest.status_code == 200
    assert manifest.json()["data"]["server_name"] == "ocr-wrongbook-mcp"

    init_r = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_a,
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert init_r.status_code == 200
    assert init_r.json()["result"]["serverInfo"]["name"] == "ocr-wrongbook-mcp"

    list_r = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_a,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    tool_names = [t["name"] for t in list_r.json()["result"]["tools"]]
    assert "search_wrong_questions" in tool_names
    assert "recall_due_reviews" in tool_names
    assert "diagnose_question_knowledge" in tool_names

    # 2. 学生 A 调用 search_wrong_questions & recall_due_reviews & find_similar & overview
    search_r = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_a,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "search_wrong_questions",
                "arguments": {"query": "对称区间 定积分 绝对值", "subject": "高等数学", "top_k": 3},
            },
        },
    )
    assert search_r.status_code == 200
    s_data = search_r.json()["result"]["structuredContent"]
    assert len(s_data["question_hits"]) >= 1
    assert "MCP_PRIVATE_A" in s_data["question_hits"][0]["stem_preview"]

    recall_r = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_a,
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "recall_due_reviews", "arguments": {"limit": 5}},
        },
    )
    assert len(recall_r.json()["result"]["structuredContent"]["recalled_items"]) >= 2

    sim_r = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_a,
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "find_similar_wrong_questions", "arguments": {"question_id": q1["id"], "top_k": 3}},
        },
    )
    assert len(sim_r.json()["result"]["structuredContent"]["similar_items"]) >= 1

    # 3. 安全防线：学生 B 通过 MCP 检索绝不可看到学生 A 的错题，查 A 的 question_id 必须报 -32602 拒绝
    search_b = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_b,
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "search_wrong_questions", "arguments": {"query": "MCP_PRIVATE_A"}},
        },
    )
    assert search_b.json()["result"]["structuredContent"]["question_hits"] == []

    idor_b = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_b,
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "find_similar_wrong_questions", "arguments": {"question_id": q1["id"]}},
        },
    )
    assert idor_b.json()["error"]["code"] == -32602

    # 4. Resources / Prompts / 未知方法错误码 -32601
    res_r = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_a,
        json={
            "jsonrpc": "2.0",
            "id": 8,
            "method": "resources/read",
            "params": {"uri": "wrongbook://knowledge-rules/summary"},
        },
    )
    res_obj = json.loads(res_r.json()["result"]["contents"][0]["text"])
    assert res_obj["total_rules"] >= 39

    prompt_r = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_a,
        json={
            "jsonrpc": "2.0",
            "id": 9,
            "method": "prompts/get",
            "params": {"name": "tutor_wrong_question", "arguments": {"subject": "高等数学", "stem_text": "求极限"}},
        },
    )
    assert "高等数学" in prompt_r.json()["result"]["messages"][0]["content"]["text"]

    unknown_r = client.post(
        "/api/v1/mcp/rpc",
        headers=headers_a,
        json={"jsonrpc": "2.0", "id": 10, "method": "nonexistent/method"},
    )
    assert unknown_r.json()["error"]["code"] == -32601


def test_mcp_stdio_real_client_server_roundtrip(client: TestClient) -> None:
    """使用官方 MCP Python SDK (stdio_client + ClientSession) 真实拉起子进程跑通端到端协议握手与工具调用。"""
    headers = register_and_login(client, "mcp_stdio_stu", role="student")
    client.post(
        "/api/v1/questions",
        headers=headers,
        json={
            "subject": "数据结构",
            "question_type": "short_answer",
            "stem_text": "STDIO_MCP_MARKER 二叉搜索树中序遍历与平衡二叉树旋转调整。",
            "answer_text": "中序遍历为升序序列",
            "error_reason": "concept_unclear",
            "note_text": "注意 LL/RR/LR/RL 四种旋转",
            "mastery_level": 2,
            "tag_ids": [],
            "ignore_duplicate": True,
        },
    )

    async def _run_stdio_roundtrip() -> None:
        env = dict(os.environ)
        env["MCP_DEFAULT_USERNAME"] = "mcp_stdio_stu"
        env["PYTHONIOENCODING"] = "utf-8"

        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "app.mcp_server"],
            cwd=str(BACKEND_DIR),
            env=env,
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init_res = await session.initialize()
                assert init_res.server_info.name == "ocr-wrongbook-mcp"

                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                assert {"search_wrong_questions", "recall_due_reviews", "diagnose_question_knowledge"}.issubset(names)

                s_res = await session.call_tool(
                    "search_wrong_questions",
                    arguments={"query": "二叉搜索树 旋转 平衡二叉树", "subject": "数据结构", "top_k": 3},
                )
                payload = json.loads(s_res.content[0].text)
                assert payload["user"] == "mcp_stdio_stu"
                assert len(payload["question_hits"]) >= 1
                assert "STDIO_MCP_MARKER" in payload["question_hits"][0]["stem_preview"]

                r_res = await session.call_tool("recall_due_reviews", arguments={"limit": 3})
                r_payload = json.loads(r_res.content[0].text)
                assert len(r_payload["recalled_items"]) >= 1

                res_read = await session.read_resource("wrongbook://system/status")
                status_obj = json.loads(res_read.contents[0].text)
                assert status_obj["server"] == "ocr-wrongbook-mcp"

                p_res = await session.get_prompt(
                    "tutor_wrong_question",
                    arguments={"subject": "数据结构", "stem_text": "二叉搜索树中序遍历"},
                )
                assert len(p_res.messages) >= 1

    asyncio.run(_run_stdio_roundtrip())
