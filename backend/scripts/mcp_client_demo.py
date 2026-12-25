"""标准 MCP Client 端到端联调演示脚本：通过官方 MCP Python SDK (stdio) 拉起并调用错题平台 MCP Server。

运行方式（在项目根目录执行）：
    backend\\.venv\\Scripts\\python.exe backend\\scripts\\mcp_client_demo.py
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

BACKEND_DIR = Path(__file__).resolve().parents[1]


async def run_demo() -> None:
    env = dict(os.environ)
    env.setdefault("MCP_DEFAULT_USERNAME", "student1")
    env["PYTHONIOENCODING"] = "utf-8"

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server"],
        cwd=str(BACKEND_DIR),
        env=env,
    )

    print("1. 正在通过标准 MCP stdio 协议拉起 ocr-wrongbook-mcp Server 并执行握手...")
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init_res = await session.initialize()
            print(f"   ✅ 握手成功！Server={init_res.server_info.name} v{init_res.server_info.version}")

            tools_res = await session.list_tools()
            print(f"\n2. 发现 {len(tools_res.tools)} 个标准 MCP Tools：")
            for t in tools_res.tools:
                print(f"   - {t.name}: {t.description}")

            res_list = await session.list_resources()
            print(f"\n3. 发现 {len(res_list.resources)} 个标准 MCP Resources：")
            for r in res_list.resources:
                print(f"   - {r.uri} ({r.name})")

            prompts_res = await session.list_prompts()
            print(f"\n4. 发现 {len(prompts_res.prompts)} 个标准 MCP Prompts：")
            for p in prompts_res.prompts:
                print(f"   - {p.name}: {p.description}")

            print("\n5. 调用 MCP Tool [search_wrong_questions]（本地向量 RAG 语义检索）...")
            search_res = await session.call_tool(
                "search_wrong_questions",
                arguments={"query": "洛必达法则 求极限 定积分", "subject": "高等数学", "top_k": 3},
            )
            search_data = json.loads(search_res.content[0].text)
            print(
                f"   ✅ 检索耗时 {search_data['retrieval_ms']} ms | "
                f"命中错题 {len(search_data['question_hits'])} 道 | 命中知识规则 {len(search_data['knowledge_hits'])} 条"
            )

            print("\n6. 调用 MCP Tool [recall_due_reviews]（艾宾浩斯遗忘曲线错题召回）...")
            recall_res = await session.call_tool("recall_due_reviews", arguments={"limit": 3})
            recall_data = json.loads(recall_res.content[0].text)
            print(
                f"   ✅ 今日到期 {recall_data['due_count']} 道 | 共召回 {len(recall_data['recalled_items'])} 道待复习错题"
            )

            print("\n7. 调用 MCP Tool [diagnose_question_knowledge]（39 类考点与最优解法诊断）...")
            diag_res = await session.call_tool(
                "diagnose_question_knowledge",
                arguments={"subject": "高等数学", "stem_text": "求极限 lim_{x->0} (e^x - 1 - x) / x^2"},
            )
            diag_data = json.loads(diag_res.content[0].text)
            print(f"   ✅ 命中题型：{diag_data['matched_rule_title']} | 最优解法：{diag_data['best_method']['name']}")

            print("\n8. 读取 MCP Resource [wrongbook://knowledge-rules/summary]...")
            res_read = await session.read_resource("wrongbook://knowledge-rules/summary")
            summary_data = json.loads(res_read.contents[0].text)
            print(f"   ✅ 已加载 {summary_data['subject_count']} 大学科共 {summary_data['total_rules']} 类结构化规则")

            print("\n🎉 标准 MCP Client ↔ MCP Server 全链路联调通过！")


if __name__ == "__main__":
    asyncio.run(run_demo())
