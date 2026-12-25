"""LangChain 多工具 Agent 端到端演示脚本（工具动态发现 + 多轮上下文记忆 + 全链路 Trace）。

运行方式（项目根目录）：
    backend\\.venv\\Scripts\\python.exe backend\\scripts\\langchain_agent_demo.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.infra.database import SessionLocal  # noqa: E402
from app.mcp_server import resolve_local_mcp_user  # noqa: E402
from app.services.langchain_agent import agent_tool_registry, wrongbook_agent  # noqa: E402


def main() -> None:
    print("== 1. 动态发现已注册 LangChain 工具 ==")
    tools = agent_tool_registry.discover()
    for t in tools:
        print(f"  - [{t['category']}] {t['name']} (v{t['version']}): {t['description']}")

    session_id = "demo-multi-turn-session"
    mode = "online" if os.environ.get("LLM_API_KEY") else "offline"
    print(f"\n== 2. 多轮对话记忆编排演示（mode={mode}, session={session_id}）==")

    turns = [
        "帮我检索高等数学里洛必达法则相关的错题",
        "把刚才第一题的同类题找出来",
        "帮我诊断一下这道题的考点和最优解法",
        "汇总我近 30 天的学情薄弱点",
    ]
    with SessionLocal() as db:
        user = resolve_local_mcp_user(db)
        for idx, q in enumerate(turns, start=1):
            res = wrongbook_agent.run(
                db=db,
                user=user,
                query=q,
                session_id=session_id,
                mode=mode,
                api_key=os.environ.get("LLM_API_KEY"),
                base_url=os.environ.get("LLM_BASE_URL"),
                model=os.environ.get("LLM_MODEL"),
            )
            step = res["steps"][0] if res["steps"] else {}
            print(
                f"\n[Turn {idx}] Q: {q}\n"
                f"  Trace={res['trace_id']} | Tool={step.get('tool')} | "
                f"UsedMemory={res['used_memory']} | Latency={res['total_latency_ms']} ms\n"
                f"  A: {res['answer']}"
            )

    print("\n== 3. 实时工具调用遥测 ==")
    for t in agent_tool_registry.discover():
        print(f"  - {t['name']}: calls={t['telemetry']['calls']}, avg={t['telemetry']['avg_latency_ms']} ms")


if __name__ == "__main__":
    main()
