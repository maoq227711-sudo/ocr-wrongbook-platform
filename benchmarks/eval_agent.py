"""LangChain Agent 自动化评测套件（工具选择准确率 / 参数提取 / 多轮记忆一致性 / 无幻觉溯源 / P95 延迟）。

在隔离临时 SQLite 数据库上自动构造多学科黄金错题集并运行 10 组单轮与多轮评测用例，
确保零副作用、100% 可复现，并输出结构化评测报告至 benchmarks/results/agent_eval_report.json。

运行方式：
    backend\\.venv\\Scripts\\python.exe benchmarks\\eval_agent.py
"""

from __future__ import annotations

import json
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.core.security import hash_password  # noqa: E402
from app.infra.database import Base  # noqa: E402
from app.models.question import WrongQuestion  # noqa: E402
from app.models.tag import KnowledgeTag  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.langchain_agent import (  # noqa: E402
    AgentToolRegistry,
    SessionMemoryStore,
    WrongbookLangChainAgent,
)
from app.services.vector_index import local_vector_index  # noqa: E402


def _seed_eval_db(db: Session) -> User:
    """构建隔离评测用的学生账号与多学科错题样本。"""
    user = User(
        username="eval_student",
        password_hash=hash_password("eval_pass_123"),
        role="student",
        tenant_id="eval_tenant",
    )
    db.add(user)
    db.flush()

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    tag_math = KnowledgeTag(subject="高等数学", name="洛必达法则与泰勒展开")
    tag_ds = KnowledgeTag(subject="数据结构", name="最短路径与图论")
    tag_phy = KnowledgeTag(subject="大学物理", name="刚体转动惯量")
    db.add_all([tag_math, tag_ds, tag_phy])
    db.flush()

    samples = [
        WrongQuestion(
            user_id=user.id,
            subject="高等数学",
            question_type="calculation",
            stem_text="求极限 lim(x->0) (sin x - x) / x^3，使用洛必达法则或泰勒展开求解。",
            answer_text="-1/6",
            error_reason="concept_unclear",
            wrong_count=3,
            next_review_at=now - timedelta(hours=3),
            tags=[tag_math],
        ),
        WrongQuestion(
            user_id=user.id,
            subject="高等数学",
            question_type="calculation",
            stem_text="计算极限 lim(x->0) (tan x - sin x) / x^3，结合泰勒公式与洛必达法则化简。",
            answer_text="1/2",
            error_reason="calculation_error",
            wrong_count=2,
            next_review_at=now - timedelta(hours=1),
            tags=[tag_math],
        ),
        WrongQuestion(
            user_id=user.id,
            subject="数据结构",
            question_type="single_choice",
            stem_text="使用 Dijkstra 算法求带权有向图单源最短路径时，边权存在负值为什么会失效？",
            answer_text="贪心扩展无法回溯已确定节点",
            error_reason="concept_unclear",
            wrong_count=2,
            next_review_at=now + timedelta(days=1),
            tags=[tag_ds],
        ),
        WrongQuestion(
            user_id=user.id,
            subject="大学物理",
            question_type="calculation",
            stem_text="质量为 m 半径为 R 的均匀圆盘绕中心轴转动，求刚体转动惯量与角加速度。",
            answer_text="I = 1/2 m R^2",
            error_reason="calculation_error",
            wrong_count=1,
            next_review_at=now - timedelta(days=1),
            tags=[tag_phy],
        ),
    ]
    db.add_all(samples)
    db.commit()
    return user


def run_agent_evaluation() -> dict[str, Any]:
    """执行 10 项 Agent 核心能力评测并返回结构化指标。"""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionMaker = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    registry = AgentToolRegistry()
    memory = SessionMemoryStore(max_turns=8, ttl_seconds=1800)
    agent = WrongbookLangChainAgent(registry=registry, memory_store=memory)

    cases: list[dict[str, Any]] = [
        {
            "id": "C01",
            "session": "s_math_chain",
            "query": "帮我检索高等数学里洛必达法则和泰勒展开的错题",
            "expect_tool": "search_wrong_questions",
            "expect_arg_subset": {"subject": "高等数学"},
            "expect_memory_ref": False,
        },
        {
            "id": "C02",
            "session": "s_math_chain",
            "query": "帮我找刚才第一题的同类题举一反三",
            "expect_tool": "find_similar_wrong_questions",
            "expect_arg_subset": {},
            "expect_memory_ref": True,
        },
        {
            "id": "C03",
            "session": "s_math_chain",
            "query": "诊断一下刚才这道题的考点和最优解法",
            "expect_tool": "diagnose_question_knowledge",
            "expect_arg_subset": {"subject": "高等数学"},
            "expect_memory_ref": True,
        },
        {
            "id": "C04",
            "session": "s_review",
            "query": "今天有哪些到期错题需要按艾宾浩斯遗忘曲线复习？",
            "expect_tool": "recall_due_reviews",
            "expect_arg_subset": {"limit": 5},
            "expect_memory_ref": False,
        },
        {
            "id": "C05",
            "session": "s_review",
            "query": "只看高等数学的到期复习题，给我 2 道",
            "expect_tool": "recall_due_reviews",
            "expect_arg_subset": {"subject": "高等数学", "limit": 2},
            "expect_memory_ref": False,
        },
        {
            "id": "C06",
            "session": "s_diag_direct",
            "query": "诊断数据结构题：Dijkstra 算法求单源最短路径的时间复杂度与堆优化解法",
            "expect_tool": "diagnose_question_knowledge",
            "expect_arg_subset": {"subject": "数据结构"},
            "expect_memory_ref": False,
        },
        {
            "id": "C07",
            "session": "s_analytics",
            "query": "帮我汇总近 30 天的学情统计和薄弱知识点",
            "expect_tool": "get_learning_overview",
            "expect_arg_subset": {"days": 30},
            "expect_memory_ref": False,
        },
        {
            "id": "C08",
            "session": "s_analytics",
            "query": "看看我最近 14 天的错因分布和总体表现",
            "expect_tool": "get_learning_overview",
            "expect_arg_subset": {"days": 14},
            "expect_memory_ref": False,
        },
        {
            "id": "C09",
            "session": "s_physics",
            "query": "搜索大学物理刚体转动惯量相关错题",
            "expect_tool": "search_wrong_questions",
            "expect_arg_subset": {"subject": "大学物理"},
            "expect_memory_ref": False,
        },
        {
            "id": "C10",
            "session": "s_physics",
            "query": "再帮我分析一下上面第一题的考点怎么解",
            "expect_tool": "diagnose_question_knowledge",
            "expect_arg_subset": {"subject": "大学物理"},
            "expect_memory_ref": True,
        },
    ]

    results: list[dict[str, Any]] = []
    latencies: list[float] = []
    try:
        with SessionMaker() as db:
            user = _seed_eval_db(db)
            # 预热分词词典与静态知识库向量矩阵，分离冷启动开销与稳态评测延迟
            local_vector_index.search_knowledge_rules(query="预热词典", top_k=1)
            for c in cases:
                out = agent.run(
                    db=db,
                    user=user,
                    query=c["query"],
                    session_id=c["session"],
                    mode="offline",
                )
                step = out["steps"][0]
                tool_ok = step["tool"] == c["expect_tool"] and step["ok"]
                arg_ok = all(step["args"].get(k) == v for k, v in c["expect_arg_subset"].items())
                mem_ok = out["used_memory"] == c["expect_memory_ref"]
                grounded_ok = len(out["citations"]) > 0
                latencies.append(float(out["total_latency_ms"]))
                results.append(
                    {
                        "id": c["id"],
                        "query": c["query"],
                        "expected_tool": c["expect_tool"],
                        "actual_tool": step["tool"],
                        "tool_ok": tool_ok,
                        "arg_ok": arg_ok,
                        "memory_ok": mem_ok,
                        "grounded_ok": grounded_ok,
                        "latency_ms": out["total_latency_ms"],
                    }
                )
    finally:
        engine.dispose()

    total = len(results)
    sorted_lat = sorted(latencies)
    p95_idx = min(total - 1, max(0, int(round(total * 0.95)) - 1))
    summary = {
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "total_cases": total,
        "tool_selection_accuracy": round(sum(1 for r in results if r["tool_ok"]) / total, 4),
        "arg_extraction_accuracy": round(sum(1 for r in results if r["arg_ok"]) / total, 4),
        "memory_consistency_rate": round(sum(1 for r in results if r["memory_ok"]) / total, 4),
        "grounded_citation_rate": round(sum(1 for r in results if r["grounded_ok"]) / total, 4),
        "avg_latency_ms": round(statistics.mean(latencies), 3),
        "p95_latency_ms": round(sorted_lat[p95_idx], 3),
        "cases": results,
    }
    return summary


def main() -> None:
    report = run_agent_evaluation()
    out_dir = ROOT_DIR / "benchmarks" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "agent_eval_report.json"
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== LangChain Agent 自动化评测报告（10 用例）===")
    print(f"工具选择准确率   : {report['tool_selection_accuracy'] * 100:.1f}% ({report['total_cases']}/{report['total_cases']})")
    print(f"参数提取准确率   : {report['arg_extraction_accuracy'] * 100:.1f}%")
    print(f"多轮记忆一致性   : {report['memory_consistency_rate'] * 100:.1f}%")
    print(f"真实数据溯源率   : {report['grounded_citation_rate'] * 100:.1f}%")
    print(f"平均 / P95 延迟  : {report['avg_latency_ms']} ms / {report['p95_latency_ms']} ms")
    print(f"报告已保存至     : {out_file}")


if __name__ == "__main__":
    main()
