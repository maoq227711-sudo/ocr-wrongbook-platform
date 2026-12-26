"""LangChain Agent 工具参数模型与动态注册中心（支持能力分类发现与实时调用遥测）。"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from typing import Any, Callable

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.mcp_server import (
    execute_mcp_diagnose_question,
    execute_mcp_find_similar,
    execute_mcp_learning_overview,
    execute_mcp_recall_due_reviews,
    execute_mcp_search_questions,
)
from app.models.user import User
from app.services.knowledge_rules import get_rule_count


# ==================== 1. LangChain StructuredTool 参数模型 ====================


class SearchQuestionsArgs(BaseModel):
    """错题与知识规则向量检索工具入参。"""

    query: str = Field(..., min_length=1, description="自然语言问题或考点关键词")
    subject: str = Field(default="", description="可选学科过滤，如 高等数学 / 数据结构 / 大学物理 / 英语")
    top_k: int = Field(default=5, ge=1, le=10, description="返回最大结果数")


class RecallDueReviewsArgs(BaseModel):
    """艾宾浩斯到期错题召回工具入参。"""

    subject: str = Field(default="", description="可选学科过滤")
    limit: int = Field(default=5, ge=1, le=20, description="召回错题条数")


class DiagnoseQuestionArgs(BaseModel):
    """5 维考点与最优解法诊断工具入参。"""

    subject: str = Field(default="高等数学", description="学科名称")
    stem_text: str = Field(..., min_length=1, description="需要诊断的题目题干")


class FindSimilarArgs(BaseModel):
    """TF-IDF 举一反三同类题检索工具入参。"""

    question_id: int = Field(..., ge=1, description="源错题 ID")
    top_k: int = Field(default=3, ge=1, le=10, description="召回相似错题数量")


class LearningOverviewArgs(BaseModel):
    """学情概览与薄弱点雷达工具入参。"""

    days: int = Field(default=30, ge=7, le=90, description="统计天数窗口")


# ==================== 2. Agent 工具注册、管理与动态发现中心 ====================


@dataclass(frozen=True)
class AgentToolMeta:
    """单个 Agent 工具的注册元信息。"""

    name: str
    category: str
    version: str
    description: str
    tags: tuple[str, ...]
    mcp_mirror: str
    args_schema: type[BaseModel]


class AgentToolRegistry:
    """线程安全的 Agent 工具注册、发现与调用统计中心。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._specs: dict[str, AgentToolMeta] = {}
        self._call_counts: dict[str, int] = {}
        self._error_counts: dict[str, int] = {}
        self._latency_ms_sum: dict[str, float] = {}
        self._register_defaults()

    def _register_defaults(self) -> None:
        """注册平台内置 5 个标准错题与学情工具（与 MCP Server 保持单源镜像）。"""
        rule_cnt = get_rule_count()
        defaults = [
            AgentToolMeta(
                name="search_wrong_questions",
                category="retrieval",
                version="1.1.0",
                description=f"基于本地 L2 归一化向量索引语义检索当前用户错题库与 {rule_cnt} 类知识规则库",
                tags=("rag", "vector", "search", "wrongbook"),
                mcp_mirror="search_wrong_questions",
                args_schema=SearchQuestionsArgs,
            ),
            AgentToolMeta(
                name="recall_due_reviews",
                category="memory_review",
                version="1.1.0",
                description="按艾宾浩斯遗忘曲线召回当前用户今日到期及即将到期高频错题",
                tags=("ebbinghaus", "review", "recall"),
                mcp_mirror="recall_due_reviews",
                args_schema=RecallDueReviewsArgs,
            ),
            AgentToolMeta(
                name="diagnose_question_knowledge",
                category="reasoning",
                version="1.1.0",
                description=f"结合 {rule_cnt} 类知识规则库与本地向量 RAG，对题干进行联想知识点与最优解法 5 维诊断",
                tags=("diagnosis", "knowledge", "rag", "tutor"),
                mcp_mirror="diagnose_question_knowledge",
                args_schema=DiagnoseQuestionArgs,
            ),
            AgentToolMeta(
                name="find_similar_wrong_questions",
                category="retrieval",
                version="1.1.0",
                description="基于 TF-IDF 余弦相似度在本人同科目错题库中检索举一反三同类题",
                tags=("tfidf", "similar", "wrongbook"),
                mcp_mirror="find_similar_wrong_questions",
                args_schema=FindSimilarArgs,
            ),
            AgentToolMeta(
                name="get_learning_overview",
                category="analytics",
                version="1.1.0",
                description="汇总当前用户学情统计、薄弱知识点分布与错因分析",
                tags=("analytics", "overview", "weakness"),
                mcp_mirror="get_learning_overview",
                args_schema=LearningOverviewArgs,
            ),
        ]
        for spec in defaults:
            self.register(spec)

    def register(self, spec: AgentToolMeta) -> None:
        """动态注册或更新工具元数据。"""
        with self._lock:
            self._specs[spec.name] = spec
            self._call_counts.setdefault(spec.name, 0)
            self._error_counts.setdefault(spec.name, 0)
            self._latency_ms_sum.setdefault(spec.name, 0.0)

    def discover(self, category: str | None = None, tag: str | None = None) -> list[dict[str, Any]]:
        """按能力分类或标签动态发现可用工具清单及实时遥测统计。"""
        cat_clean = (category or "").strip().lower()
        tag_clean = (tag or "").strip().lower()
        with self._lock:
            items: list[dict[str, Any]] = []
            for name, spec in self._specs.items():
                if cat_clean and spec.category.lower() != cat_clean:
                    continue
                if tag_clean and tag_clean not in {t.lower() for t in spec.tags}:
                    continue
                calls = self._call_counts.get(name, 0)
                errs = self._error_counts.get(name, 0)
                avg_ms = round(self._latency_ms_sum.get(name, 0.0) / calls, 3) if calls > 0 else 0.0
                items.append(
                    {
                        "name": spec.name,
                        "category": spec.category,
                        "version": spec.version,
                        "description": spec.description,
                        "tags": list(spec.tags),
                        "mcp_mirror": spec.mcp_mirror,
                        "parameters_schema": spec.args_schema.model_json_schema(),
                        "telemetry": {
                            "calls": calls,
                            "errors": errs,
                            "avg_latency_ms": avg_ms,
                        },
                    }
                )
            return items

    def record_execution(self, tool_name: str, latency_ms: float, ok: bool) -> None:
        """记录单次工具执行耗时与成功率，供观测接口实时查看。"""
        with self._lock:
            self._call_counts[tool_name] = self._call_counts.get(tool_name, 0) + 1
            self._latency_ms_sum[tool_name] = self._latency_ms_sum.get(tool_name, 0.0) + latency_ms
            if not ok:
                self._error_counts[tool_name] = self._error_counts.get(tool_name, 0) + 1

    def build_langchain_tools(self, db: Session, user: User) -> list[BaseTool]:
        """为指定已鉴权用户构造绑定其数据隔离作用域的 LangChain StructuredTool 列表。"""

        def _wrap_json(fn: Callable[..., dict[str, Any]]) -> Callable[..., str]:
            def _runner(**kwargs: Any) -> str:
                data = fn(**kwargs)
                return json.dumps(data, ensure_ascii=False)

            return _runner

        return [
            StructuredTool.from_function(
                func=_wrap_json(
                    lambda query, subject="", top_k=5: execute_mcp_search_questions(
                        db, user, query=query, subject=subject, top_k=top_k
                    )
                ),
                name="search_wrong_questions",
                description=self._specs["search_wrong_questions"].description,
                args_schema=SearchQuestionsArgs,
            ),
            StructuredTool.from_function(
                func=_wrap_json(
                    lambda subject="", limit=5: execute_mcp_recall_due_reviews(
                        db, user, subject=subject, limit=limit
                    )
                ),
                name="recall_due_reviews",
                description=self._specs["recall_due_reviews"].description,
                args_schema=RecallDueReviewsArgs,
            ),
            StructuredTool.from_function(
                func=_wrap_json(
                    lambda subject="高等数学", stem_text="": execute_mcp_diagnose_question(
                        db, user, subject=subject, stem_text=stem_text
                    )
                ),
                name="diagnose_question_knowledge",
                description=self._specs["diagnose_question_knowledge"].description,
                args_schema=DiagnoseQuestionArgs,
            ),
            StructuredTool.from_function(
                func=_wrap_json(
                    lambda question_id, top_k=3: execute_mcp_find_similar(
                        db, user, question_id=question_id, top_k=top_k
                    )
                ),
                name="find_similar_wrong_questions",
                description=self._specs["find_similar_wrong_questions"].description,
                args_schema=FindSimilarArgs,
            ),
            StructuredTool.from_function(
                func=_wrap_json(
                    lambda days=30: execute_mcp_learning_overview(db, user, days=days)
                ),
                name="get_learning_overview",
                description=self._specs["get_learning_overview"].description,
                args_schema=LearningOverviewArgs,
            ),
        ]
