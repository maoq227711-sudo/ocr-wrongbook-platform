"""基于 LangChain Core 的多工具 Agent 编排引擎、动态注册中心与会话记忆系统。

核心架构设计（单源复用 MCP 业务引擎，支持联网 LLM 与零 Key 离线双模运行）：
1. AgentToolRegistry：统一管理平台 5 类错题与学情工具的元数据、能力分类与动态发现；
2. SessionMemoryStore：线程安全、按 (tenant_id, user_id, session_id) 强隔离的多轮滑动窗口记忆，
   同时维护 LangChain BaseMessage 历史与结构化实体上下文（最近学科、错题 ID 列表与题干映射），
   保障多轮指代（如“找第一题的同类题”“诊断刚才那道题”）的上下文一致性；
3. WrongbookLangChainAgent：基于 langchain_core.tools.StructuredTool + BaseMessage 构建 ReAct
   工具调用闭环；联网模式使用 ChatOpenAI.bind_tools() 驱动真实大模型规划，离线模式使用确定性
   规划器驱动同一批 StructuredTool 执行，并记录全链路步骤 Trace 与实时观测指标。
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import sign_file_url
from app.core.tenant import get_user_tenant_id
from app.mcp_server import (
    execute_mcp_diagnose_question,
    execute_mcp_find_similar,
    execute_mcp_learning_overview,
    execute_mcp_recall_due_reviews,
    execute_mcp_search_questions,
)
from app.models.question import WrongQuestion
from app.models.user import User
from app.services.knowledge_rules import OFFLINE_KNOWLEDGE_RULES, get_rule_count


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


# ==================== 3. 多租户强隔离 Agent 会话记忆与 Context Window 预算管理 ====================


def estimate_tokens(text: str) -> int:
    """中英混合轻量 Token 估算器（无需重型词表加载，精确刻画 Context Window 占用趋势）。"""
    if not text:
        return 0
    cjk_cnt = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other_cnt = len(text) - cjk_cnt
    # 中文约 1.4 token/字，英文与符号约 0.35 token/字符
    return max(1, int(round(cjk_cnt * 1.4 + other_cnt * 0.35)))


@dataclass
class AgentSessionMemory:
    """单会话记忆状态：LangChain 对话消息窗口 + Token 预算摘要 + 结构化实体记忆。"""

    session_id: str
    tenant_id: str
    user_id: int
    messages: list[BaseMessage] = field(default_factory=list)
    summary_text: str = ""
    compressed_turns: int = 0
    entities: dict[str, Any] = field(
        default_factory=lambda: {
            "last_subject": "",
            "last_question_ids": [],
            "last_question_stems": {},
            "last_question_subjects": {},
            "last_tool": "",
            "turn_count": 0,
        }
    )
    purged_epochs: dict[int, int] = field(default_factory=dict)
    updated_at: float = field(default_factory=time.time)


def _is_purged_key(key: Any, purged_epochs: dict[int, int], cutoff: int) -> bool:
    """判断错题 ID 或字典键（兼容 int/str）是否被晚于 cutoff 的墓碑屏蔽。"""
    try:
        qid = int(key)
    except (TypeError, ValueError):
        return False
    return purged_epochs.get(qid, 0) > cutoff


class SessionMemoryStore:
    """线程安全、支持 Context Window Token 预算压缩与 TTL 淘汰的 Agent 记忆存储（严格按 tenant+user+session 隔离）。"""

    def __init__(self, max_turns: int = 8, ttl_seconds: int = 3600, max_tokens: int = 1600) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[tuple[str, int, str], AgentSessionMemory] = {}
        self._op_seq: int = 0
        self.max_turns = max_turns
        self.ttl_seconds = ttl_seconds
        self.max_tokens = max_tokens

    def current_seq(self) -> int:
        """线程安全地返回当前单调递增操作序号快照。"""
        with self._lock:
            return self._op_seq

    def _evict_expired_locked(self) -> None:
        now = time.time()
        expired = [k for k, v in self._sessions.items() if now - v.updated_at > self.ttl_seconds]
        for k in expired:
            del self._sessions[k]

    def _calc_memory_tokens_locked(self, mem: AgentSessionMemory) -> int:
        total = estimate_tokens(mem.summary_text) if mem.summary_text else 0
        for m in mem.messages:
            total += estimate_tokens(str(m.content))
        return total

    def _compact_if_needed_locked(self, mem: AgentSessionMemory) -> None:
        """超轮次或超 Context Window Token 预算时，自动将最旧轮次折叠压缩进滚动摘要。"""
        max_msgs = self.max_turns * 2
        while len(mem.messages) > 2 and (
            len(mem.messages) > max_msgs or self._calc_memory_tokens_locked(mem) > self.max_tokens
        ):
            old_u = mem.messages.pop(0)
            old_a = mem.messages.pop(0) if mem.messages else None
            u_snip = str(old_u.content).replace("\n", " ")[:36]
            a_snip = str(old_a.content).replace("\n", " ")[:48] if old_a else ""
            piece = f"问:{u_snip} -> 答:{a_snip}"
            merged = f"{mem.summary_text}；{piece}" if mem.summary_text else piece
            # 限制摘要长度，避免摘要自身撑爆 Token 预算
            mem.summary_text = merged[-260:]
            mem.compressed_turns += 1

    def get_or_create(self, tenant_id: str, user_id: int, session_id: str) -> AgentSessionMemory:
        key = (tenant_id, user_id, session_id)
        with self._lock:
            self._evict_expired_locked()
            mem = self._sessions.get(key)
            if mem is None:
                mem = AgentSessionMemory(session_id=session_id, tenant_id=tenant_id, user_id=user_id)
                self._sessions[key] = mem
            mem.updated_at = time.time()
            return mem

    def append_turn(
        self,
        tenant_id: str,
        user_id: int,
        session_id: str,
        user_msg: HumanMessage,
        ai_msg: AIMessage,
        entity_updates: dict[str, Any] | None = None,
        request_seq: int | None = None,
    ) -> dict[str, Any]:
        """追加一轮对话消息并触发 Context Window 预算检查与自动摘要压缩，同步更新结构化实体记忆。"""
        cutoff = 0 if request_seq is None else request_seq
        with self._lock:
            self._evict_expired_locked()
            key = (tenant_id, user_id, session_id)
            mem = self._sessions.get(key)
            if mem is None:
                mem = AgentSessionMemory(session_id=session_id, tenant_id=tenant_id, user_id=user_id)
                self._sessions[key] = mem
            mem.messages.extend([user_msg, ai_msg])
            self._compact_if_needed_locked(mem)
            mem.entities["turn_count"] = int(mem.entities.get("turn_count", 0)) + 1
            if entity_updates:
                purged = mem.purged_epochs
                accepted_qids: set[int] = set()
                for k, v in entity_updates.items():
                    if v is None or v == "":
                        continue
                    # 序号作用域墓碑防线：仅过滤在本轮开始后被 purge_question 抹除的错题，放行删后新建复用 ID 的新实体
                    if purged and k == "last_question_ids" and isinstance(v, list):
                        kept_ids: list[Any] = []
                        for x in v:
                            if _is_purged_key(x, purged, cutoff):
                                continue
                            kept_ids.append(x)
                            try:
                                accepted_qids.add(int(x))
                            except (TypeError, ValueError):
                                pass
                        v = kept_ids
                    elif purged and k in ("last_question_stems", "last_question_subjects") and isinstance(v, dict):
                        kept_map: dict[Any, Any] = {}
                        for ek, ev in v.items():
                            if _is_purged_key(ek, purged, cutoff):
                                continue
                            kept_map[ek] = ev
                            try:
                                accepted_qids.add(int(ek))
                            except (TypeError, ValueError):
                                pass
                        v = kept_map
                    mem.entities[k] = v
                # 清理已通过校验并被新实体覆盖的过期墓碑键，避免字典持续膨胀
                if purged and accepted_qids:
                    for qid in accepted_qids:
                        if purged.get(qid, 0) <= cutoff:
                            purged.pop(qid, None)
            mem.updated_at = time.time()
            return self._snapshot_locked(mem)

    def get_snapshot(self, tenant_id: str, user_id: int, session_id: str) -> dict[str, Any]:
        """导出可序列化的会话记忆与 Context Window 预算快照，供观测接口与前端展示。"""
        with self._lock:
            self._evict_expired_locked()
            mem = self._sessions.get((tenant_id, user_id, session_id))
            if mem is None:
                return {
                    "session_id": session_id,
                    "exists": False,
                    "turn_count": 0,
                    "entities": {},
                    "history": [],
                    "context_window": {
                        "used_tokens": 0,
                        "max_tokens": self.max_tokens,
                        "utilization_pct": 0.0,
                        "compressed_turns": 0,
                        "summary_text": "",
                        "boundary_strategy": "sliding_window_with_auto_summary",
                    },
                }
            return self._snapshot_locked(mem)

    def clear(self, tenant_id: str, user_id: int, session_id: str) -> bool:
        with self._lock:
            return self._sessions.pop((tenant_id, user_id, session_id), None) is not None

    def purge_question(self, user_id: int, question_id: int) -> int:
        """线程安全地从指定用户的全部会话记忆中彻底抹除已删除错题，返回受影响会话数。"""
        qid = int(question_id)
        qid_str = str(qid)
        # 精确匹配 [ID=N]、独立无方括号 ID=N 与 #N（防止误伤 ID=N0、MYID=N、#N0 等）
        marker_re = re.compile(rf"(?:\[ID={qid}\]|(?<![A-Za-z0-9_])ID={qid}(?!\d)|#{qid}(?!\d))")
        affected = 0

        with self._lock:
            self._evict_expired_locked()
            self._op_seq += 1
            seq = self._op_seq
            for (_, uid, _), mem in self._sessions.items():
                if uid != user_id:
                    continue

                # 无条件登记带单调操作序号的墓碑，拦阻并发 run() 在锁外执行工具后通过 append_turn 回写复活
                mem.purged_epochs[qid] = seq
                changed = False
                deleted_stem_prefixes: list[str] = []

                # 1. 从 last_question_ids 中剔除目标错题（兼容 int 与 str）
                last_ids = mem.entities.get("last_question_ids")
                if isinstance(last_ids, list) and last_ids:
                    new_ids = [x for x in last_ids if str(x) != qid_str]
                    if len(new_ids) != len(last_ids):
                        mem.entities["last_question_ids"] = new_ids
                        changed = True

                # 2. 从 last_question_stems 与 last_question_subjects 同步删键（兼容 int 与 str）
                stems = mem.entities.get("last_question_stems")
                if isinstance(stems, dict):
                    for key in (qid, qid_str):
                        if key in stems:
                            raw_stem = str(stems.pop(key) or "").replace("\n", " ").strip()
                            if len(raw_stem) >= 6:
                                deleted_stem_prefixes.append(raw_stem[:16])
                            changed = True

                subjects = mem.entities.get("last_question_subjects")
                if isinstance(subjects, dict):
                    for key in (qid, qid_str):
                        if key in subjects:
                            subjects.pop(key, None)
                            changed = True

                # 3. 过滤移除含目标编号标记的历史消息（优先按 Human/AI 成对移除保持结构安全）
                if mem.messages:
                    new_messages: list[BaseMessage] = []
                    msg_removed = False
                    idx = 0
                    msgs = mem.messages
                    while idx < len(msgs):
                        cur = msgs[idx]
                        if (
                            isinstance(cur, HumanMessage)
                            and idx + 1 < len(msgs)
                            and isinstance(msgs[idx + 1], AIMessage)
                        ):
                            nxt = msgs[idx + 1]
                            if marker_re.search(str(cur.content)) or marker_re.search(str(nxt.content)):
                                msg_removed = True
                            else:
                                new_messages.append(cur)
                                new_messages.append(nxt)
                            idx += 2
                            continue
                        if marker_re.search(str(cur.content)):
                            msg_removed = True
                        else:
                            new_messages.append(cur)
                        idx += 1
                    if msg_removed:
                        mem.messages = new_messages
                        changed = True

                # 4. 剔除摘要中提及目标编号或被删题干前缀的片段
                if mem.summary_text:
                    segments = [seg.strip() for seg in mem.summary_text.split("；") if seg.strip()]
                    kept_segments: list[str] = []
                    summary_changed = False
                    for seg in segments:
                        if marker_re.search(seg) or any(prefix in seg for prefix in deleted_stem_prefixes):
                            summary_changed = True
                        else:
                            kept_segments.append(seg)
                    if summary_changed:
                        mem.summary_text = "；".join(kept_segments)
                        changed = True

                if changed:
                    mem.updated_at = time.time()
                    affected += 1

        return affected

    def _snapshot_locked(self, mem: AgentSessionMemory) -> dict[str, Any]:
        used_tokens = self._calc_memory_tokens_locked(mem)
        util_pct = round(min(100.0, (used_tokens / max(1, self.max_tokens)) * 100.0), 1)
        return {
            "session_id": mem.session_id,
            "exists": True,
            "turn_count": int(mem.entities.get("turn_count", 0)),
            "entities": {
                "last_subject": mem.entities.get("last_subject", ""),
                "last_question_ids": list(mem.entities.get("last_question_ids", [])),
                "last_tool": mem.entities.get("last_tool", ""),
            },
            "context_window": {
                "used_tokens": used_tokens,
                "max_tokens": self.max_tokens,
                "utilization_pct": util_pct,
                "compressed_turns": mem.compressed_turns,
                "summary_text": mem.summary_text,
                "boundary_strategy": "sliding_window_with_auto_summary",
            },
            "history": [
                {
                    "role": "user" if isinstance(m, HumanMessage) else "assistant",
                    "content": str(m.content),
                }
                for m in mem.messages
            ],
            "updated_at": datetime.fromtimestamp(mem.updated_at, tz=timezone.utc).isoformat(),
        }


# ==================== 4. 轻量意图规划与多轮指代消解（供离线模式与评测复用） ====================

SUBJECT_ALIASES: tuple[tuple[str, str], ...] = (
    ("高等数学", "高等数学"),
    ("高数", "高等数学"),
    ("微积分", "高等数学"),
    ("线性代数", "线性代数"),
    ("线代", "线性代数"),
    ("概率论与数理统计", "概率论与数理统计"),
    ("概率论", "概率论与数理统计"),
    ("概率统计", "概率论与数理统计"),
    ("数据结构", "数据结构"),
    ("算法", "数据结构"),
    ("大学物理", "大学物理"),
    ("大物", "大学物理"),
    ("物理", "大学物理"),
    ("大学英语", "英语"),
    ("英语", "英语"),
    ("计算机网络", "计算机网络"),
    ("计网", "计算机网络"),
    ("操作系统", "操作系统"),
)

_OS_SUBJECT_RE = re.compile(r"(?<![a-zA-Z])os(?![a-zA-Z])", flags=re.IGNORECASE)

_CN_DIGIT_MAP: dict[str, int] = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

_ORDINAL_STRIP_RE = re.compile(r"第\s*(?:\d+|[一二两三四五六七八九十]+)\s*[道条个题]?")
_ARABIC_COUNT_RE = re.compile(r"(\d+)\s*[道条个题]")
_CN_COUNT_RE = re.compile(
    r"((?:[一二两三四五六七八九]?十[一二两三四五六七八九]?)|[一二两三四五六七八九])\s*[道条个题]"
)
_SINGULAR_REF_RE = re.compile(
    r"(?:那一道|这一道|那一条|这一条|那一题|这一题|那道|这道|那条|这条|那题|这题|"
    r"(?:最新|最近|刚录|新录)(?:的)?(?:那|这)?个(?:错题|题))"
)

_DOMAIN_TASK_KEYWORDS: tuple[str, ...] = (
    "错题", "题目", "原图", "图片", "照片", "带图", "有图", "最新", "最近", "刚录", "新录",
    "全部", "所有", "检索", "搜索", "查找", "查一下", "展示", "显示", "列出", "复习", "到期",
    "艾宾浩斯", "遗忘曲线", "抽查", "今天该学", "该学啥", "该学什么", "同类", "相似", "举一反三",
    "诊断", "考点", "解法", "怎么解", "怎么算", "怎么做", "解题", "讲讲", "解析一下", "讲解一下",
    "做错", "学情", "薄弱", "统计", "错因", "表现", "总览", "概览",
)

_DOMAIN_FORMULA_RE = re.compile(
    r"(?:lim|sin|cos|tan|arctan|arcsin|ln\(|log|dx|dy|dt|∫|∂|∑|√|∞|\^|"
    r"dijkstra|floyd|prim|kruskal|avl|bst|kmp|tcp|udp|http|dns|lru|fifo|osi|cov|mle)",
    flags=re.IGNORECASE,
)

_GREETING_EXACT: frozenset[str] = frozenset(
    {
        "你好", "您好", "你好呀", "你好啊", "你好哈", "嗨", "哈喽", "哈啰",
        "hello", "hi", "hey", "在吗", "在不在", "在么", "有人吗",
        "早上好", "早安", "上午好", "中午好", "下午好", "晚上好", "晚安",
        "兄弟", "兄弟在吗", "哈喽兄弟", "你好兄弟", "测试", "test",
    }
)
_GREETING_RE = re.compile(r"^(?:你好|您好|哈喽|哈啰|嗨|hello|hi|hey|在吗|在不在|早上好|下午好|晚上好)[呀啊哈吗嘛呢哦啦]*$")

_IDENTITY_HELP_KEYWORDS: tuple[str, ...] = (
    "你是谁", "你叫什么", "你是什么", "你能干什么", "你能做什么", "你会什么", "你会干嘛",
    "能干嘛", "能做什么", "有什么功能", "怎么用", "如何使用", "使用说明", "帮助", "help",
    "介绍一下", "介绍自己",
)

_THANKS_BYE_EXACT: frozenset[str] = frozenset(
    {
        "谢谢", "谢谢你", "感谢", "多谢", "辛苦了", "太棒了", "不错", "厉害",
        "好的", "好滴", "好哒", "明白", "了解了", "懂了", "收到",
        "ok", "okay", "嗯", "嗯嗯", "再见", "拜拜", "bye", "byebye", "回见", "88", "886",
    }
)

_CHITCHAT_KEYWORDS: tuple[str, ...] = (
    "天气", "笑话", "讲个故事", "聊聊", "聊天", "无聊", "吃饭", "吃了吗", "睡了吗",
    "早饭", "午饭", "晚饭", "心情", "开心", "难过", "几岁", "多大", "男朋友", "女朋友",
    "夸夸我", "加油", "哈哈", "呵呵", "嘿嘿",
)


def _get_rule_domain_keywords() -> frozenset[str]:
    """收集离线知识规则库中长度 >= 2 的核心学科词，防止短考点查询被误拦截为闲聊。"""
    kws: set[str] = set()
    for rule in OFFLINE_KNOWLEDGE_RULES:
        for kw in rule.keywords:
            clean_kw = kw.strip().lower()
            if len(clean_kw) >= 2:
                kws.add(clean_kw)
    return frozenset(kws)


def _parse_cn_number(token: str) -> int | None:
    """解析 1~99 中文数词（含“十一”“十二”“二十”等复合中文数字）。"""
    t = (token or "").strip()
    if not t:
        return None
    if t in _CN_DIGIT_MAP:
        return _CN_DIGIT_MAP[t]
    if "十" in t:
        parts = t.split("十", 1)
        tens = _CN_DIGIT_MAP.get(parts[0], 1) if parts[0] else 1
        ones = _CN_DIGIT_MAP.get(parts[1], 0) if parts[1] else 0
        return tens * 10 + ones
    return None


def _extract_requested_count(
    text: str,
    default: int,
    min_val: int = 1,
    max_val: int = 10,
    allow_singular_ref: bool = True,
) -> int:
    """从自然语言精准解析用户请求的题目数量（支持阿拉伯数字、中文一~九十九、单数指代，并排除序数误判）。"""
    cleaned = _ORDINAL_STRIP_RE.sub(" ", text or "")
    m_num = _ARABIC_COUNT_RE.search(cleaned)
    if m_num:
        return max(min_val, min(int(m_num.group(1)), max_val))
    m_cn = _CN_COUNT_RE.search(cleaned)
    if m_cn:
        val = _parse_cn_number(m_cn.group(1))
        if val is not None:
            return max(min_val, min(val, max_val))
    if allow_singular_ref and _SINGULAR_REF_RE.search(cleaned):
        return max(min_val, min(1, max_val))
    return default


def _classify_offline_chat_intent(
    query: str,
    entities: dict[str, Any],
) -> tuple[str, str] | None:
    """识别离线模式下的日常问候/身份引导/致谢/闲聊，避免误将日常对话送入错题检索，同时绝不误拦短考点词。"""
    q = (query or "").strip()
    if not q:
        return None
    q_low = q.lower()
    q_norm = re.sub(r"[\s,，.。!！?？~～、；;:：\"'‘’“”()（）]+", "", q_low)

    # 硬护栏：凡包含学科词、业务任务词、多轮指代（且存在历史题）或数学/代码公式特征，绝不拦截为闲聊
    if any(kw in q for kw, _ in SUBJECT_ALIASES) or _OS_SUBJECT_RE.search(q):
        return None
    if any(kw in q for kw in _DOMAIN_TASK_KEYWORDS):
        return None
    if entities.get("last_question_ids") and any(
        w in q for w in ("刚才", "上面", "这道", "这题", "那道", "那题", "第一", "第二", "第三", "它的")
    ):
        return None
    if _DOMAIN_FORMULA_RE.search(q):
        return None

    rule_cnt = get_rule_count()
    # 明确日常问候/身份帮助/致谢/闲聊优先于宽泛规则关键词判定（防止“今天天气比较冷”撞“比较”跳过闲聊）
    if q_norm in _GREETING_EXACT or bool(_GREETING_RE.match(q_norm)):
        return (
            "greeting",
            "你好！我是你的错题学习助手（当前为「离线零 Key 规则模式」，零费用、毫秒级响应）。\n\n"
            "你可以直接这样问我：\n"
            "- **查错题 / 原图卡片**：如「把我错题本里最新的那道错题发给我」「给我最新三道带图错题」\n"
            "- **到期复习召回**：如「今天有哪些到期错题需要复习？」「给我两道到期复习题」\n"
            "- **考点诊断与同类题**：如「帮我诊断刚才第一题的考点和解法」「找第一题的同类题」\n"
            "- **学情薄弱点统计**：如「我有几道错题？」「汇总近 30 天薄弱知识点」\n\n"
            "如需自由开放闲聊或复杂题目逐行推导，可在上方切至「在线大模型模式」并填入 API Key。",
        )

    if any(kw in q_norm for kw in _IDENTITY_HELP_KEYWORDS):
        return (
            "identity_help",
            f"我是轻量 OCR 试卷识别与错题归集平台的 AI 学习助手 Agent，内置 5 项错题与学情工具及 {rule_cnt} 类离线考点规则库：\n"
            "1. **语义与浏览搜题**：按关键词、学科或最新/带图条件直出高清原题卡片；\n"
            "2. **艾宾浩斯到期复习**：精准召回今日到期及即将到期高频错题；\n"
            "3. **5 维考点诊断**：匹配同学科知识规则与最优解法，绝不跨科串味；\n"
            "4. **举一反三同类题**：支持跨轮指代“刚才第一题的同类题”；\n"
            "5. **个人学情总览**：统计错题数、到期数与薄弱知识点分布。\n\n"
            "当前为离线规则路由模式，试着发一句「把我错题本里最新的那道错题发给我」吧！",
        )

    if q_norm in _THANKS_BYE_EXACT:
        return (
            "thanks_bye",
            "不客气！随时需要查错题、找最新原图、抽查到期复习或查看学情薄弱点，直接告诉我即可。",
        )

    if any(kw in q_norm for kw in _CHITCHAT_KEYWORDS):
        return (
            "chitchat",
            "收到！不过当前处于「离线零 Key 规则模式」（本地不运行聊天大模型），我暂时没法自由闲聊，也已帮你拦截了这次消息，不会把它拿去错题库硬搜。\n\n"
            "如果你现在想处理错题，可以直接说：\n"
            "- 「把我错题本里最新的那道错题发给我」\n"
            "- 「今天有哪些到期错题需要复习？」\n"
            "- 「汇总我近 30 天的学情薄弱点」\n\n"
            "如果想和我自由聊天或让 AI 逐行讲解难题，点击上方切换到「在线大模型模式」即可。",
        )

    return None


def _extract_subject(text: str, fallback_subject: str = "") -> str:
    for kw, canonical in SUBJECT_ALIASES:
        if kw in text:
            return canonical
    if _OS_SUBJECT_RE.search(text or ""):
        return "操作系统"
    # 若存在明确跨轮指代词且未重新指定学科，沿用记忆中的上一轮学科
    if fallback_subject and any(w in text for w in ("刚才", "上面", "这道", "第一", "第二", "继续", "它的", "这题", "同类")):
        return fallback_subject
    return ""


def _extract_ordinal_index(text: str) -> int:
    """从自然语言提取序号指代（默认第 1 题 -> 下标 0）。"""
    if any(k in text for k in ("第二", "第2", "2题")):
        return 1
    if any(k in text for k in ("第三", "第3", "3题")):
        return 2
    return 0


def _plan_offline_tool_call(
    query: str,
    entities: dict[str, Any],
) -> tuple[str | None, dict[str, Any], bool]:
    """根据用户提问与会话实体记忆，规划标准 LangChain 工具调用（日常问候/闲聊返回 None 跳过工具）。

    返回：(tool_name_or_none, tool_args, used_memory_reference)
    """
    q = (query or "").strip()

    # 0. 前置问候/身份引导/致谢/闲聊拦截，绝不将日常对话硬塞入错题检索
    chat_hit = _classify_offline_chat_intent(q, entities)
    if chat_hit is not None:
        intent_kind, reply_text = chat_hit
        return None, {"intent": intent_kind, "reply": reply_text}, False

    last_subject = str(entities.get("last_subject") or "")
    last_qids: list[int] = list(entities.get("last_question_ids") or [])
    last_stems: dict[int, str] = dict(entities.get("last_question_stems") or {})
    last_subjects: dict[int, str] = dict(entities.get("last_question_subjects") or {})
    subject = _extract_subject(q, fallback_subject=last_subject)

    # 1. 同类题 / 举一反三（支持显式 ID 或多轮指代“刚才第一题/这道题”，禁用单数指代防“这道题”误截断 top_k=1）
    if any(k in q for k in ("同类题", "相似题", "举一反三", "类似题", "类似错题", "相近的题", "差不多的题")):
        sim_k = _extract_requested_count(q, default=3, min_val=1, max_val=10, allow_singular_ref=False)
        explicit_id = re.search(r"(?:id|ID|编号|题号|错题)\s*[=:：#]?\s*(\d+)", q)
        if explicit_id:
            return "find_similar_wrong_questions", {"question_id": int(explicit_id.group(1)), "top_k": sim_k}, False
        if last_qids:
            idx = min(_extract_ordinal_index(q), len(last_qids) - 1)
            return "find_similar_wrong_questions", {"question_id": int(last_qids[idx]), "top_k": sim_k}, True

    # 2. 学情总览 / 薄弱点雷达 / 错因统计 / 口语问错题数量
    if any(
        k in q
        for k in (
            "学情", "薄弱", "统计", "错因分布", "总体情况", "学习概览", "表现",
            "多少道错题", "有几道错题", "错题总数", "错题数量", "总结一下错题", "错题情况",
        )
    ):
        days_match = re.search(r"(\d+)\s*天", q)
        days = max(7, min(int(days_match.group(1)), 90)) if days_match else 30
        return "get_learning_overview", {"days": days}, False

    # 3. 艾宾浩斯到期复习召回
    if any(
        k in q
        for k in (
            "到期", "今天复习", "今日复习", "待复习", "遗忘曲线", "艾宾浩斯", "抽查",
            "今天该学", "今天该复习", "该复习什么", "复习什么", "要复习",
        )
    ):
        limit = _extract_requested_count(q, default=5, min_val=1, max_val=20)
        return "recall_due_reviews", {"subject": subject, "limit": limit}, bool(subject and subject == last_subject and subject not in q)

    # 4. 考点诊断与最优解法推荐（支持直接贴题干，或指代“诊断刚才那道题/第一题的考点”）
    is_pronoun_ref = any(k in q for k in ("这道", "这题", "那道", "那题", "刚才", "第一", "第二", "它的", "上面"))
    if any(k in q for k in ("诊断", "考点", "怎么解", "解法", "解题思路", "最优方法", "联想到什么", "怎么算", "怎么做")) or (
        any(k in q for k in ("帮我讲讲", "给我讲讲", "讲讲", "解析一下", "讲解一下"))
        and ((is_pronoun_ref and bool(last_qids)) or bool(subject) or len(q) >= 10)
    ):
        if is_pronoun_ref and last_qids:
            idx = min(_extract_ordinal_index(q), len(last_qids) - 1)
            qid = int(last_qids[idx])
            stem = last_stems.get(qid, q)
            subj = last_subjects.get(qid) or subject or "高等数学"
            return "diagnose_question_knowledge", {"subject": subj, "stem_text": stem}, True
        # 直接提取题干诊断
        cleaned_stem = re.sub(
            r"^(请帮我|帮我|给我|麻烦)?(诊断一下|分析一下|解析一下|讲解一下|讲讲|诊断|分析)?(这道|这题|下面这道)?(题的考点|题目|考点和解法)?[：:\s]*",
            "",
            q,
        ).strip()
        return "diagnose_question_knowledge", {"subject": subject or "高等数学", "stem_text": cleaned_stem or q}, False

    # 5. 默认走本地向量 RAG 语义检索错题库与知识规则（精准解析阿拉伯/中文数字与单数指代）
    top_k = _extract_requested_count(q, default=5, min_val=1, max_val=10)
    return "search_wrong_questions", {"query": q, "subject": subject, "top_k": top_k}, bool(subject and subject == last_subject and subject not in q)


def _extract_entities_from_tool_result(
    tool_name: str,
    tool_args: dict[str, Any],
    parsed: dict[str, Any],
    prev_entities: dict[str, Any],
) -> dict[str, Any]:
    """从工具返回结果中提取结构化实体，供后续多轮对话消解指代。"""
    updates: dict[str, Any] = {"last_tool": tool_name}
    stems = dict(prev_entities.get("last_question_stems") or {})
    subjects = dict(prev_entities.get("last_question_subjects") or {})
    qids: list[int] = []

    if tool_name == "search_wrong_questions":
        if parsed.get("subject") and parsed["subject"] != "ALL":
            updates["last_subject"] = parsed["subject"]
        for hit in parsed.get("question_hits", []):
            qid = int(hit["question_id"])
            qids.append(qid)
            stems[qid] = str(hit.get("stem_preview") or hit.get("stem_text") or "")
            subjects[qid] = str(hit.get("subject") or "")
            if not updates.get("last_subject") and subjects[qid]:
                updates["last_subject"] = subjects[qid]
    elif tool_name == "recall_due_reviews":
        for item in parsed.get("recalled_items", []):
            qid = int(item["question_id"])
            qids.append(qid)
            stems[qid] = str(item.get("stem_text") or "")
            subjects[qid] = str(item.get("subject") or "")
            if not updates.get("last_subject") and subjects[qid]:
                updates["last_subject"] = subjects[qid]
    elif tool_name == "find_similar_wrong_questions":
        if parsed.get("subject"):
            updates["last_subject"] = parsed["subject"]
        for item in parsed.get("similar_items", []):
            qid = int(item["id"])
            qids.append(qid)
            stems[qid] = str(item.get("stem_text") or "")
            subjects[qid] = str(parsed.get("subject") or "")
    elif tool_name == "diagnose_question_knowledge":
        if tool_args.get("subject"):
            updates["last_subject"] = str(tool_args["subject"])

    if qids:
        updates["last_question_ids"] = qids
        updates["last_question_stems"] = stems
        updates["last_question_subjects"] = subjects
    return updates


def _collect_card_refs_from_tool(
    tool_name: str,
    parsed: dict[str, Any],
    fallback_qid: int | None = None,
) -> list[dict[str, Any]]:
    """从单次工具返回中抽取命中的错题 ID 及相关性元信息，供多模态原题图文卡片统一回表签发。"""
    refs: list[dict[str, Any]] = []
    if tool_name == "search_wrong_questions":
        for h in parsed.get("question_hits", []):
            if h.get("question_id") is not None:
                refs.append(
                    {
                        "question_id": int(h["question_id"]),
                        "relation": "vector_hit",
                        "score": h.get("score"),
                    }
                )
    elif tool_name == "recall_due_reviews":
        for it in parsed.get("recalled_items", []):
            if it.get("question_id") is not None:
                refs.append(
                    {
                        "question_id": int(it["question_id"]),
                        "relation": "due_review",
                        "is_due_now": bool(it.get("is_due_now")),
                    }
                )
    elif tool_name == "find_similar_wrong_questions":
        for s in parsed.get("similar_items", []):
            if s.get("id") is not None:
                refs.append(
                    {
                        "question_id": int(s["id"]),
                        "relation": "similar_question",
                        "similarity": s.get("similarity"),
                    }
                )
    elif tool_name == "diagnose_question_knowledge":
        if fallback_qid is not None:
            refs.append({"question_id": int(fallback_qid), "relation": "diagnosed_source"})
        for h in parsed.get("rag_references", {}).get("history_hits", []):
            if h.get("question_id") is not None:
                refs.append(
                    {
                        "question_id": int(h["question_id"]),
                        "relation": "vector_hit",
                        "score": h.get("score"),
                    }
                )
    return refs


def _hydrate_question_cards(
    db: Session,
    user: User,
    card_refs: list[dict[str, Any]],
    limit: int = 8,
) -> list[dict[str, Any]]:
    """批量安全回表构建多模态错题卡片：强制校验归属防越权，实时签发新鲜 HMAC 原题图片 URL。"""
    if not card_refs:
        return []
    ordered_meta: dict[int, dict[str, Any]] = {}
    for ref in card_refs:
        qid = int(ref["question_id"])
        if qid not in ordered_meta:
            ordered_meta[qid] = dict(ref)
        if len(ordered_meta) >= limit:
            break

    qids = list(ordered_meta.keys())
    stmt = select(WrongQuestion).where(WrongQuestion.id.in_(qids))
    if user.role != "admin":
        stmt = stmt.where(WrongQuestion.user_id == user.id)
    rows = {q.id: q for q in db.scalars(stmt).all()}

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cards: list[dict[str, Any]] = []
    for qid in qids:
        q = rows.get(qid)
        if q is None:
            continue
        meta = ordered_meta[qid]
        signed_img = sign_file_url(q.source_img_url)
        cards.append(
            {
                "question_id": q.id,
                "subject": q.subject,
                "question_type": q.question_type,
                "stem_text": q.stem_text,
                "stem_preview": q.stem_text[:120],
                "answer_text": q.answer_text,
                "error_reason": q.error_reason,
                "wrong_count": q.wrong_count,
                "mastery_level": q.mastery_level,
                "tags": [t.name for t in q.tags],
                "source_img_url": signed_img,
                "has_image": bool(signed_img),
                "is_due_now": bool(meta.get("is_due_now")) if "is_due_now" in meta else (q.next_review_at <= now),
                "score": meta.get("score"),
                "similarity": meta.get("similarity"),
                "relation": str(meta.get("relation") or "vector_hit"),
            }
        )
    return cards


def _render_grounded_answer(tool_name: str, parsed: dict[str, Any], used_memory: bool) -> tuple[str, list[dict[str, Any]]]:
    """将工具返回的真实数据库/RAG 数据综合为无幻觉、可溯源的中文回答。"""
    citations: list[dict[str, Any]] = []
    prefix = "（已自动结合本会话历史上下文）" if used_memory else ""

    if tool_name == "search_wrong_questions":
        q_hits = parsed.get("question_hits", [])
        kb_hits = parsed.get("knowledge_hits", [])
        lines = [f"{prefix}已通过本地向量 RAG 检索完成（耗时 {parsed.get('retrieval_ms', 0)} ms）："]
        if q_hits:
            img_cnt = sum(1 for h in q_hits if h.get("has_image") or h.get("source_img_url"))
            img_note = f"，其中 {img_cnt} 道附带错题本高清原图，已在下方直接展开原题图片卡片" if img_cnt > 0 else ""
            lines.append(f"- 命中个人历史错题 {len(q_hits)} 道{img_note}：")
            for idx, h in enumerate(q_hits[:3], start=1):
                stem_show = str(h.get("stem_preview") or h.get("stem_text") or "")[:60]
                img_tag = "[原图]" if (h.get("has_image") or h.get("source_img_url")) else ""
                lines.append(f"  {idx}. [ID={h['question_id']}][{h['subject']}]{img_tag} {stem_show}（相关度 {h['score']}）")
                citations.append(
                    {
                        "type": "wrong_question",
                        "id": h["question_id"],
                        "score": h["score"],
                        "has_image": bool(h.get("has_image") or h.get("source_img_url")),
                    }
                )
        else:
            lines.append("- 当前个人错题库中暂未检索到匹配的错题（可换个考点关键词、指定学科，或说「展示我错题本里最新的那道错题」）。")
        if kb_hits:
            lines.append(f"- 关联知识规则 {len(kb_hits)} 条：")
            for k in kb_hits[:3]:
                lines.append(f"  · [{k['subject']}] {k['title']} -> 最优解法：{k['best_method']}")
                citations.append({"type": "knowledge_rule", "id": k["rule_id"], "score": k["score"]})
        return "\n".join(lines), citations

    if tool_name == "recall_due_reviews":
        items = parsed.get("recalled_items", [])
        due_cnt = parsed.get("due_count", 0)
        img_cnt = sum(1 for it in items if it.get("has_image") or it.get("source_img_url"))
        img_note = f"（含 {img_cnt} 道高清原题图，下方已同步展示原题卡片）" if img_cnt > 0 else ""
        lines = [f"{prefix}按艾宾浩斯遗忘曲线为你召回 {len(items)} 道复习题（其中当前已到期 {due_cnt} 道）{img_note}："]
        for idx, it in enumerate(items[:5], start=1):
            tag_flag = "已到期" if it.get("is_due_now") else "即将到期"
            img_tag = "[原图]" if (it.get("has_image") or it.get("source_img_url")) else ""
            lines.append(f"{idx}. [ID={it['question_id']}][{it['subject']}][{tag_flag}]{img_tag} {it['stem_text'][:65]}")
            citations.append(
                {
                    "type": "due_review",
                    "id": it["question_id"],
                    "is_due": it.get("is_due_now"),
                    "has_image": bool(it.get("has_image") or it.get("source_img_url")),
                }
            )
        if not items:
            lines.append("当前筛选范围内暂无待复习错题。")
        return "\n".join(lines), citations

    if tool_name == "diagnose_question_knowledge":
        kps = parsed.get("associated_knowledge", [])
        best = parsed.get("best_method", {})
        methods = parsed.get("available_methods", [])
        lines = [
            f"{prefix}已完成 5 维考点诊断：",
            f"- 联想知识点：{'、'.join(kps) if kps else '综合题型分析'}",
            f"- 推荐最优解法：{best.get('name', '常规分步法')}（{best.get('reason', '')}）",
            f"- 备选方法数：{len(methods)} 种；易错诊断：{parsed.get('error_diagnosis', '')}",
        ]
        for k in parsed.get("rag_references", {}).get("knowledge_hits", [])[:2]:
            citations.append({"type": "knowledge_rule", "id": k["rule_id"], "score": k["score"]})
        return "\n".join(lines), citations

    if tool_name == "find_similar_wrong_questions":
        sim = parsed.get("similar_items", [])
        src_id = parsed.get("source_question_id")
        lines = [f"{prefix}已基于错题 ID={src_id}（{parsed.get('subject', '')}）通过 TF-IDF 召回 {len(sim)} 道举一反三同类题："]
        for idx, s in enumerate(sim, start=1):
            img_tag = "[原图]" if (s.get("has_image") or s.get("source_img_url")) else ""
            lines.append(f"{idx}. [ID={s['id']}]{img_tag} {s['stem_text'][:65]}（相似度 {s['similarity']}）")
            citations.append(
                {
                    "type": "similar_question",
                    "id": s["id"],
                    "similarity": s["similarity"],
                    "has_image": bool(s.get("has_image") or s.get("source_img_url")),
                }
            )
        if not sim:
            lines.append("当前同科目错题库中暂未发现超过相似度阈值的同类错题。")
        return "\n".join(lines), citations

    # get_learning_overview
    summary = parsed.get("summary") if isinstance(parsed.get("summary"), dict) else {}
    total = int(summary.get("total_questions", 0))
    due = int(summary.get("today_due_count", 0))
    radar = parsed.get("knowledge_radar", [])
    weak_str = (
        "、".join(f"{w['name']}({w['question_count']}题/薄弱分{w['weakness_score']})" for w in radar[:3])
        if radar
        else "暂无明显集中薄弱点"
    )
    lines = [
        f"{prefix}近 {parsed.get('days', 30)} 天个人学情总览：",
        f"- 累计收录错题：{total} 道，当前到期复习：{due} 道；",
        f"- 高频薄弱知识点：{weak_str}。",
    ]
    citations.append({"type": "analytics_overview", "total_questions": total, "today_due_count": due})
    return "\n".join(lines), citations


# 纯错题召回类工具集合：离线模式下仅执行此类工具且命中卡片时，前端直出原题图片卡片
CARD_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "search_wrong_questions",
        "recall_due_reviews",
        "find_similar_wrong_questions",
    }
)


def _resolve_display_mode(
    actual_mode: str,
    steps: list[dict[str, Any]],
    question_cards: list[dict[str, Any]],
) -> str:
    """根据运行模式、执行工具类型与卡片命中情况计算前端 display_mode 协议值。"""
    if not question_cards:
        return "text_only"
    if actual_mode == "offline" and steps and all(str(s.get("tool") or "") in CARD_ONLY_TOOLS for s in steps):
        return "cards_only"
    return "cards_with_analysis"


# ==================== 5. 主 Agent 编排执行器（双模：LangChain LLM / 离线 ReAct） ====================


class WrongbookLangChainAgent:
    """基于 LangChain Core 的双模错题学习 Agent（工具注册发现 + 多轮记忆 + 全链路 Trace）。"""

    SYSTEM_PROMPT = (
        "你是轻量 OCR 错题平台的 AI 学习导师 Agent。"
        "当用户仅进行日常打招呼、闲聊、致谢或询问你的功能时，直接用亲切简洁的中文自然回复，不要无故调用错题检索工具。"
        "回答用户关于错题检索、到期复习、考点诊断、同类题举一反三或学情统计的问题时，"
        "必须优先调用已注册的 LangChain 工具获取真实数据库与 RAG 数据，严禁编造不存在的错题 ID 或统计数字。"
        "当用户明确指定题目数量（如“最新那道”代表 1 道、“最新三道”代表 3 道）时，必须准确传递对应的 top_k 或 limit 参数。"
        "系统会自动把你调用工具命中的错题渲染为带原题裁剪图片的多模态卡片展示在前端，你只需聚焦清晰总结与解题思路，无需重复输出原始图片链接。"
    )

    def __init__(
        self,
        registry: AgentToolRegistry | None = None,
        memory_store: SessionMemoryStore | None = None,
    ) -> None:
        self.registry = registry or agent_tool_registry
        self.memory_store = memory_store or agent_memory_store

    def _prune_stale_memory_entities(self, db: Session, user: User, mem: AgentSessionMemory) -> None:
        """纵深防线：规划前二次回表校验实体记忆中的错题 ID 实存性，剔除已删幽灵错题。"""
        with self.memory_store._lock:
            raw_ids = list(mem.entities.get("last_question_ids") or [])
        if not raw_ids:
            return

        candidate_ids: list[int] = []
        for item in raw_ids:
            try:
                candidate_ids.append(int(item))
            except (TypeError, ValueError):
                continue
        candidate_set = set(candidate_ids)

        if candidate_ids:
            stmt = select(WrongQuestion.id).where(WrongQuestion.id.in_(candidate_ids))
            if user.role != "admin":
                stmt = stmt.where(WrongQuestion.user_id == user.id)
            alive_ids = {int(row_id) for row_id in db.scalars(stmt).all()}
        else:
            alive_ids = set()

        stale_ids = candidate_set - alive_ids
        stale_strs = {str(qid) for qid in stale_ids}

        # 仅剔除本次确认已不存在的 ID，避免误删并发查库期间新写入的实体
        with self.memory_store._lock:
            cur_ids = list(mem.entities.get("last_question_ids") or [])
            if cur_ids:
                filtered_ids: list[Any] = []
                for item in cur_ids:
                    try:
                        qid_val = int(item)
                    except (TypeError, ValueError):
                        continue
                    if qid_val in stale_ids:
                        continue
                    filtered_ids.append(item)
                mem.entities["last_question_ids"] = filtered_ids

            if stale_ids:
                stems = mem.entities.get("last_question_stems")
                if isinstance(stems, dict):
                    for qid in stale_ids:
                        stems.pop(qid, None)
                    for qid_s in stale_strs:
                        stems.pop(qid_s, None)
                subjects = mem.entities.get("last_question_subjects")
                if isinstance(subjects, dict):
                    for qid in stale_ids:
                        subjects.pop(qid, None)
                    for qid_s in stale_strs:
                        subjects.pop(qid_s, None)

    def run(
        self,
        db: Session,
        user: User,
        query: str,
        session_id: str | None = None,
        mode: str = "offline",
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        llm_override: Any | None = None,
        max_steps: int = 4,
    ) -> dict[str, Any]:
        """执行一轮 LangChain Tool-Calling Agent 推理与记忆持久化，返回完整可观测 Trace。"""
        clean_q = (query or "").strip()
        if not clean_q:
            raise ValueError("提问内容 query 不能为空")

        t0 = time.perf_counter()
        trace_id = f"ag-{uuid.uuid4().hex[:12]}"
        tenant_id = get_user_tenant_id(user)
        sid = (session_id or "").strip() or f"sess-{uuid.uuid4().hex[:10]}"

        mem = self.memory_store.get_or_create(tenant_id, user.id, sid)
        # 在首次读取会话快照与查库前记录单调操作序号，供结尾 append_turn 精确区分并发删题与后续复用 ID 的新题
        start_seq = self.memory_store.current_seq()
        # 纵深防线：在使用实体上下文规划前，剔除数据库中已被物理删除的幽灵错题
        self._prune_stale_memory_entities(db, user, mem)
        with self.memory_store._lock:
            history_snapshot = list(mem.messages)
            summary_snapshot = mem.summary_text
            entities_snapshot: dict[str, Any] = {
                **mem.entities,
                "last_question_ids": list(mem.entities.get("last_question_ids") or []),
                "last_question_stems": dict(mem.entities.get("last_question_stems") or {}),
                "last_question_subjects": dict(mem.entities.get("last_question_subjects") or {}),
            }
        lc_tools = self.registry.build_langchain_tools(db, user)
        tool_map: dict[str, BaseTool] = {t.name: t for t in lc_tools}

        steps: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        card_refs: list[dict[str, Any]] = []
        entity_updates: dict[str, Any] = {}
        used_memory = False
        actual_mode = "offline"

        use_online = (mode == "online" and bool(api_key)) or (llm_override is not None)
        if use_online:
            actual_mode = "online"
            answer, steps, citations, card_refs, entity_updates = self._run_online_llm_loop(
                query=clean_q,
                history=history_snapshot,
                summary_text=summary_snapshot,
                prev_entities=entities_snapshot,
                lc_tools=lc_tools,
                tool_map=tool_map,
                api_key=api_key,
                base_url=base_url,
                model=model,
                llm_override=llm_override,
                max_steps=max_steps,
            )
            used_memory = len(history_snapshot) > 0 or bool(summary_snapshot)
        else:
            tool_name, tool_args, used_memory = _plan_offline_tool_call(clean_q, entities_snapshot)
            if tool_name is None:
                answer = str(tool_args.get("reply") or "你好！请问需要查找哪道错题或查看复习计划？")
            else:
                tool = tool_map[tool_name]
                step_t0 = time.perf_counter()
                ok_flag = True
                err_msg = ""
                parsed: dict[str, Any] = {}
                try:
                    raw_json = tool.invoke(tool_args)
                    parsed = json.loads(raw_json) if isinstance(raw_json, str) else dict(raw_json)
                except Exception as exc:
                    ok_flag = False
                    err_msg = str(exc)
                step_ms = round((time.perf_counter() - step_t0) * 1000.0, 3)
                self.registry.record_execution(tool_name, step_ms, ok_flag)

                steps.append(
                    {
                        "step": 1,
                        "tool": tool_name,
                        "args": tool_args,
                        "ok": ok_flag,
                        "error": err_msg,
                        "latency_ms": step_ms,
                        "used_memory_ref": used_memory,
                    }
                )
                if ok_flag:
                    entity_updates = _extract_entities_from_tool_result(tool_name, tool_args, parsed, entities_snapshot)
                    answer, citations = _render_grounded_answer(tool_name, parsed, used_memory)
                    diag_ref_qid: int | None = None
                    if tool_name == "diagnose_question_knowledge" and used_memory:
                        prev_qids = list(entities_snapshot.get("last_question_ids") or [])
                        if prev_qids:
                            idx = min(_extract_ordinal_index(clean_q), len(prev_qids) - 1)
                            diag_ref_qid = int(prev_qids[idx])
                    card_refs = _collect_card_refs_from_tool(tool_name, parsed, fallback_qid=diag_ref_qid)
                else:
                    answer = f"调用工具 `{tool_name}` 时遇到问题：{err_msg}"

        question_cards = _hydrate_question_cards(db, user, card_refs)
        display_mode = _resolve_display_mode(actual_mode, steps, question_cards)

        mem_snapshot = self.memory_store.append_turn(
            tenant_id=tenant_id,
            user_id=user.id,
            session_id=sid,
            user_msg=HumanMessage(content=clean_q),
            ai_msg=AIMessage(content=answer),
            entity_updates=entity_updates,
            request_seq=start_seq,
        )
        total_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        return {
            "trace_id": trace_id,
            "session_id": sid,
            "mode": actual_mode,
            "display_mode": display_mode,
            "answer": answer,
            "used_memory": used_memory,
            "steps": steps,
            "citations": citations,
            "question_cards": question_cards,
            "memory_snapshot": mem_snapshot,
            "total_latency_ms": total_ms,
        }

    def _run_online_llm_loop(
        self,
        query: str,
        history: list[BaseMessage],
        summary_text: str,
        prev_entities: dict[str, Any],
        lc_tools: list[BaseTool],
        tool_map: dict[str, BaseTool],
        api_key: str | None,
        base_url: str | None,
        model: str | None,
        llm_override: Any | None,
        max_steps: int,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        """联网模式：通过 ChatOpenAI.bind_tools() 驱动标准 LangChain 多步 ReAct 工具调用循环。"""
        if llm_override is not None:
            llm_with_tools = llm_override.bind_tools(lc_tools) if hasattr(llm_override, "bind_tools") else llm_override
        else:
            from langchain_openai import ChatOpenAI

            client_kwargs: dict[str, Any] = {
                "api_key": api_key,
                "model": (model or "gpt-4o-mini").strip(),
                "temperature": 0.2,
                "timeout": 45,
            }
            if base_url and base_url.strip():
                client_kwargs["base_url"] = base_url.strip().rstrip("/")
            llm_with_tools = ChatOpenAI(**client_kwargs).bind_tools(lc_tools)

        sys_prompt = self.SYSTEM_PROMPT
        if summary_text:
            sys_prompt = f"{sys_prompt}\n\n【历史对话压缩摘要】\n{summary_text}"
        messages: list[BaseMessage] = [SystemMessage(content=sys_prompt)]
        messages.extend(history)
        messages.append(HumanMessage(content=query))

        steps: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        card_refs: list[dict[str, Any]] = []
        entity_updates: dict[str, Any] = {}
        final_answer = ""

        for step_idx in range(1, max(1, max_steps) + 1):
            ai_msg = llm_with_tools.invoke(messages)
            messages.append(ai_msg)
            tool_calls = getattr(ai_msg, "tool_calls", None) or []
            if not tool_calls:
                final_answer = str(ai_msg.content or "").strip()
                break

            for tc in tool_calls:
                t_name = str(tc.get("name") or "")
                t_args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                tc_id = str(tc.get("id") or f"call_{step_idx}_{uuid.uuid4().hex[:6]}")
                tool = tool_map.get(t_name)
                st0 = time.perf_counter()
                ok_flag = True
                err_msg = ""
                tool_output = ""
                if tool is None:
                    ok_flag = False
                    err_msg = f"未注册的工具：{t_name}"
                    tool_output = json.dumps({"error": err_msg}, ensure_ascii=False)
                else:
                    try:
                        tool_output = str(tool.invoke(t_args))
                        parsed = json.loads(tool_output)
                        entity_updates.update(
                            _extract_entities_from_tool_result(t_name, t_args, parsed, prev_entities)
                        )
                        _, step_cites = _render_grounded_answer(t_name, parsed, used_memory=False)
                        citations.extend(step_cites)
                        card_refs.extend(_collect_card_refs_from_tool(t_name, parsed))
                    except Exception as exc:
                        ok_flag = False
                        err_msg = str(exc)
                        tool_output = json.dumps({"error": err_msg}, ensure_ascii=False)
                step_ms = round((time.perf_counter() - st0) * 1000.0, 3)
                self.registry.record_execution(t_name, step_ms, ok_flag)
                steps.append(
                    {
                        "step": len(steps) + 1,
                        "tool": t_name,
                        "args": t_args,
                        "ok": ok_flag,
                        "error": err_msg,
                        "latency_ms": step_ms,
                    }
                )
                messages.append(ToolMessage(content=tool_output, tool_call_id=tc_id, name=t_name))

        if not final_answer:
            final_answer = "已完成工具检索与多步编排，请查看关联错题与溯源引用。"
        return final_answer, steps, citations, card_refs, entity_updates

    def run_study_plan_workflow(
        self,
        db: Session,
        user: User,
        subject: str = "",
        limit: int = 5,
    ) -> dict[str, Any]:
        """执行 3 阶段教育复习 Workflow（到期错题召回 -> 批量考点诊断 -> 个性化复习计划合成）。"""
        t0 = time.perf_counter()
        workflow_id = f"wf-{uuid.uuid4().hex[:12]}"
        safe_limit = max(1, min(int(limit), 10))
        stages: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []

        # Stage 1：按艾宾浩斯曲线召回到期与高频待复习错题
        s1_t0 = time.perf_counter()
        recalled = execute_mcp_recall_due_reviews(db, user, subject=subject, limit=safe_limit)
        s1_ms = round((time.perf_counter() - s1_t0) * 1000.0, 3)
        self.registry.record_execution("recall_due_reviews", s1_ms, True)
        recalled_items = recalled.get("recalled_items", [])
        stages.append(
            {
                "stage": 1,
                "name": "艾宾浩斯到期错题召回",
                "tool": "recall_due_reviews",
                "status": "completed",
                "latency_ms": s1_ms,
                "output_summary": f"召回 {len(recalled_items)} 道错题（当前已到期 {recalled.get('due_count', 0)} 道）",
            }
        )

        # Stage 2：对召回错题逐题调用离线知识规则库 + 本地向量 RAG 提炼考点与最优解法
        s2_t0 = time.perf_counter()
        action_items: list[dict[str, Any]] = []
        kp_freq: dict[str, int] = {}
        for item in recalled_items:
            diag = execute_mcp_diagnose_question(
                db,
                user,
                subject=str(item.get("subject") or "高等数学"),
                stem_text=str(item.get("stem_text") or ""),
            )
            kps = list(diag.get("associated_knowledge") or [])
            for kp in kps:
                kp_freq[kp] = kp_freq.get(kp, 0) + 1
            best = diag.get("best_method") or {}
            action_items.append(
                {
                    "question_id": item["question_id"],
                    "subject": item["subject"],
                    "question_type": item.get("question_type", "calculation"),
                    "stem_text": str(item.get("stem_text") or ""),
                    "stem_preview": str(item.get("stem_text") or "")[:90],
                    "answer_text": str(item.get("answer_text") or ""),
                    "source_img_url": item.get("source_img_url"),
                    "has_image": bool(item.get("source_img_url")),
                    "is_due_now": bool(item.get("is_due_now")),
                    "wrong_count": int(item.get("wrong_count", 1)),
                    "mastery_level": int(item.get("mastery_level", 1)),
                    "tags": list(item.get("tags") or []),
                    "associated_knowledge": kps[:3],
                    "recommended_method": str(best.get("name") or "分步拆解法"),
                    "error_diagnosis": str(diag.get("error_diagnosis") or ""),
                    "estimated_minutes": 6 if int(item.get("wrong_count", 1)) >= 2 else 4,
                }
            )
            citations.append(
                {
                    "type": "workflow_question",
                    "id": item["question_id"],
                    "subject": item["subject"],
                    "has_image": bool(item.get("source_img_url")),
                }
            )
        s2_ms = round((time.perf_counter() - s2_t0) * 1000.0, 3)
        self.registry.record_execution("diagnose_question_knowledge", s2_ms, True)
        stages.append(
            {
                "stage": 2,
                "name": "批量考点诊断与最优解法匹配",
                "tool": "diagnose_question_knowledge",
                "status": "completed",
                "latency_ms": s2_ms,
                "output_summary": f"完成 {len(action_items)} 道题的 5 维诊断，提炼出 {len(kp_freq)} 个关联考点",
            }
        )

        # Stage 3：结合 30 天学情看板合成今日个性化复习方案
        s3_t0 = time.perf_counter()
        overview = execute_mcp_learning_overview(db, user, days=30)
        s3_ms = round((time.perf_counter() - s3_t0) * 1000.0, 3)
        self.registry.record_execution("get_learning_overview", s3_ms, True)

        top_kps = [k for k, _ in sorted(kp_freq.items(), key=lambda x: x[1], reverse=True)[:4]]
        total_minutes = sum(int(x["estimated_minutes"]) for x in action_items)
        summary_block = overview.get("summary") or {}
        if action_items:
            plan_summary = (
                f"今日建议专注复习 {len(action_items)} 道优先错题（预计耗时 {total_minutes} 分钟），"
                f"重点攻克：{'、'.join(top_kps) if top_kps else '综合题型巩固'}。"
                f"当前错题本共 {summary_block.get('total_questions', 0)} 题，"
                f"今日到期 {summary_block.get('today_due_count', 0)} 题。"
            )
        else:
            plan_summary = "当前筛选学科下暂无待复习错题，可先上传新试卷或放宽学科筛选条件。"

        stages.append(
            {
                "stage": 3,
                "name": "学情聚合与个性化计划合成",
                "tool": "get_learning_overview",
                "status": "completed",
                "latency_ms": s3_ms,
                "output_summary": f"生成 {len(action_items)} 项复习清单（预计 {total_minutes} 分钟）",
            }
        )

        total_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "workflow_id": workflow_id,
            "workflow_name": "smart_daily_study_plan",
            "user": user.username,
            "tenant_id": get_user_tenant_id(user),
            "subject_filter": subject.strip() or "ALL",
            "plan_summary": plan_summary,
            "estimated_minutes": total_minutes,
            "priority_knowledge_points": top_kps,
            "action_items": action_items,
            "stages": stages,
            "citations": citations,
            "total_latency_ms": total_ms,
        }


# 全局单例：供 FastAPI 路由、CLI Demo 与自动化评测套件共享
agent_tool_registry = AgentToolRegistry()
agent_memory_store = SessionMemoryStore(max_turns=8, ttl_seconds=3600, max_tokens=1600)
wrongbook_agent = WrongbookLangChainAgent(
    registry=agent_tool_registry,
    memory_store=agent_memory_store,
)
