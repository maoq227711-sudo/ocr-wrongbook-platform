"""轻量 OCR 错题平台标准 MCP Server（基于官方 MCP Python SDK v2，支持 stdio / streamable-http）。

设计原则：
1. 严格复用核心业务服务（本地向量 RAG、艾宾浩斯复习召回、113 类知识规则诊断、TF-IDF 相似题与学情看板）；
2. stdio 传输严格保持 stdout 纯净仅输出 JSON-RPC 2.0 协议帧，日志全部定向至 stderr；
3. 提供纯业务执行函数供 FastAPI JWT 鉴权 HTTP MCP 路由复用，做到单源真值与防越权隔离。

本地独立启动（stdio 模式，供 Claude Desktop / Cursor / MCP Client 拉起）：
    backend\\.venv\\Scripts\\python.exe -m app.mcp_server
"""

import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

import jieba
from mcp.server.mcpserver import MCPServer
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

# MCP stdio 模式下 stdout 专用于 JSON-RPC 帧传输，静默 jieba 提示并将日志统一输出至 stderr
jieba.setLogLevel(logging.ERROR)
logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

from app.core.config import get_settings  # noqa: E402
from app.core.security import sign_file_url  # noqa: E402
from app.core.tenant import get_user_tenant_id, pg_auth_lookup_context, set_pg_tenant_context  # noqa: E402
from app.infra.database import SessionLocal  # noqa: E402
from app.models.question import WrongQuestion  # noqa: E402
from app.models.tag import KnowledgeTag  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.ai_helper import suggest_question_diagnosis  # noqa: E402
from app.services.analytics_service import get_personal_overview  # noqa: E402
from app.services.dedup_service import find_similar_questions  # noqa: E402
from app.services.knowledge_rules import (  # noqa: E402
    OFFLINE_KNOWLEDGE_RULES,
    get_covered_subjects,
    get_rule_count,
    get_subject_aliases,
    normalize_subject_name,
)
from app.services.review_service import EBBINGHAUS_STAGES_DAYS  # noqa: E402
from app.services.vector_index import get_retriever  # noqa: E402

MCP_PROTOCOL_VERSION = "2025-03-26"


# ==================== 纯业务执行函数（stdio 与 HTTP JWT MCP 共享单源逻辑） ====================


def resolve_local_mcp_user(db: Session, username: str | None = None) -> User:
    """解析本地 stdio MCP Server 绑定的只读目标用户，并在 PG RLS 下立即切换至该用户租户作用域。"""
    target_name = (username or os.environ.get("MCP_DEFAULT_USERNAME") or "student1").strip()
    with pg_auth_lookup_context(db):
        user = db.scalar(select(User).where(User.username == target_name))
        if user is None:
            user = db.scalar(select(User).order_by(User.id.asc()))
    if user is None:
        raise ValueError(f"未找到可用用户（target={target_name}），请先初始化数据库或注册账号")
    set_pg_tenant_context(db, get_user_tenant_id(user), is_admin=(user.role == "admin"))
    return user


def execute_mcp_search_questions(
    db: Session,
    user: User,
    query: str,
    subject: str = "",
    top_k: int = 5,
) -> dict[str, Any]:
    """MCP 工具 1：基于本地 L2 归一化向量索引联合检索错题库与离线知识规则库。"""
    clean_q = (query or "").strip()
    if not clean_q:
        raise ValueError("检索关键词 query 不能为空")
    safe_k = max(1, min(int(top_k), 10))
    subj = subject.strip() or None

    retriever = get_retriever()
    q_hits, q_ms = retriever.search_user_questions(
        db=db,
        user_id=user.id,
        query=clean_q,
        subject=subj,
        top_k=safe_k,
    )
    if retriever.is_pure_browse_query(clean_q, subject=subj):
        kb_hits, kb_ms = [], 0.0
    else:
        kb_subj = subj
        if kb_subj is None and q_hits:
            hit_subjects = {
                normalize_subject_name(h.get("subject"))
                for h in q_hits
                if normalize_subject_name(h.get("subject"))
            }
            if len(hit_subjects) == 1:
                kb_subj = next(iter(hit_subjects))
        kb_hits, kb_ms = retriever.search_knowledge_rules(
            query=clean_q, subject=kb_subj, top_k=min(safe_k, 5)
        )
    return {
        "user": user.username,
        "tenant_id": get_user_tenant_id(user),
        "query": clean_q,
        "subject": subj or "ALL",
        "retrieval_ms": round(kb_ms + q_ms, 3),
        "question_hits": q_hits,
        "knowledge_hits": kb_hits,
    }


def execute_mcp_recall_due_reviews(
    db: Session,
    user: User,
    subject: str = "",
    limit: int = 5,
) -> dict[str, Any]:
    """MCP 工具 2：按艾宾浩斯遗忘曲线召回今日到期错题（若无到期则补充即将到期高频错题）。"""
    safe_limit = max(1, min(int(limit), 20))
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    stmt = select(WrongQuestion).where(
        WrongQuestion.user_id == user.id,
        WrongQuestion.deleted_at.is_(None),
    )
    subj = subject.strip()
    if subj:
        stmt = stmt.where(WrongQuestion.subject.in_(get_subject_aliases(subj)))

    due_rows = list(
        db.scalars(
            stmt.where(WrongQuestion.next_review_at <= now)
            .order_by(WrongQuestion.next_review_at.asc(), WrongQuestion.wrong_count.desc())
            .limit(safe_limit)
        ).all()
    )
    upcoming_rows: list[WrongQuestion] = []
    if len(due_rows) < safe_limit:
        due_ids = [r.id for r in due_rows]
        up_stmt = stmt.where(WrongQuestion.next_review_at > now)
        if due_ids:
            up_stmt = up_stmt.where(WrongQuestion.id.not_in(due_ids))
        upcoming_rows = list(
            db.scalars(
                up_stmt.order_by(WrongQuestion.next_review_at.asc(), WrongQuestion.wrong_count.desc()).limit(
                    safe_limit - len(due_rows)
                )
            ).all()
        )

    tid = get_user_tenant_id(user)

    def _pack(q: WrongQuestion, is_due: bool) -> dict[str, Any]:
        return {
            "question_id": q.id,
            "subject": q.subject,
            "question_type": q.question_type,
            "stem_text": q.stem_text,
            "answer_text": q.answer_text,
            "error_reason": q.error_reason,
            "source_img_url": sign_file_url(q.source_img_url, tenant_id=tid, user_id=q.user_id),
            "has_image": bool(q.source_img_url),
            "wrong_count": q.wrong_count,
            "mastery_level": q.mastery_level,
            "review_stage": q.review_stage,
            "is_due_now": is_due,
            "next_review_at": q.next_review_at.isoformat(),
            "tags": [t.name for t in q.tags],
        }

    return {
        "user": user.username,
        "tenant_id": get_user_tenant_id(user),
        "stages_days": EBBINGHAUS_STAGES_DAYS,
        "due_count": len(due_rows),
        "recalled_items": [_pack(q, True) for q in due_rows] + [_pack(q, False) for q in upcoming_rows],
    }


def execute_mcp_diagnose_question(
    db: Session,
    user: User,
    subject: str,
    stem_text: str,
) -> dict[str, Any]:
    """MCP 工具 3：调用离线知识规则库 + 本地向量 RAG 对错题进行 5 维考点与最优解法诊断。"""
    clean_subj = (subject or "").strip() or "高等数学"
    clean_stem = (stem_text or "").strip()
    if not clean_stem:
        raise ValueError("题干 stem_text 不能为空")

    tag_stmt = select(KnowledgeTag).where(KnowledgeTag.subject.in_(get_subject_aliases(clean_subj)))
    if user.role != "admin":
        user_tid = get_user_tenant_id(user)
        tag_stmt = tag_stmt.where(or_(KnowledgeTag.tenant_id.is_(None), KnowledgeTag.tenant_id == user_tid))
    tags = list(db.scalars(tag_stmt).all())
    tag_dicts = [{"id": t.id, "name": t.name} for t in tags]

    diag = suggest_question_diagnosis(
        subject=clean_subj,
        stem_text=clean_stem,
        available_tags=tag_dicts,
        mode="offline",
    )
    retriever = get_retriever()
    kb_hits, kb_ms = retriever.search_knowledge_rules(query=clean_stem, subject=clean_subj, top_k=3)
    hist_hits, hist_ms = retriever.search_user_questions(
        db=db,
        user_id=user.id,
        query=clean_stem,
        subject=clean_subj,
        top_k=2,
        enable_intent_routing=False,
    )
    diag["rag_references"] = {
        "retrieval_ms": round(kb_ms + hist_ms, 3),
        "knowledge_hits": kb_hits,
        "history_hits": hist_hits,
    }
    return diag


def execute_mcp_find_similar(
    db: Session,
    user: User,
    question_id: int,
    top_k: int = 3,
) -> dict[str, Any]:
    """MCP 工具 4：基于 TF-IDF 余弦相似度在本人同科目错题库召回 Top-K 举一反三同类题。"""
    q = db.get(WrongQuestion, int(question_id))
    if q is None or q.deleted_at is not None or (user.role != "admin" and q.user_id != user.id):
        raise ValueError(f"错题不存在或无权访问（question_id={question_id}）")
    safe_k = max(1, min(int(top_k), 10))
    items = find_similar_questions(
        db=db,
        user_id=q.user_id,
        subject=q.subject,
        stem_text=q.stem_text,
        exclude_question_id=q.id,
        threshold=0.18,
        top_k=safe_k,
    )
    return {"source_question_id": q.id, "subject": q.subject, "similar_items": items}


def execute_mcp_learning_overview(
    db: Session,
    user: User,
    days: int = 30,
) -> dict[str, Any]:
    """MCP 工具 5：汇总当前用户学情统计、薄弱知识点雷达与错因分布。"""
    safe_days = max(7, min(int(days), 90))
    overview = get_personal_overview(db=db, user_id=user.id, days=safe_days)
    return {
        "user": user.username,
        "tenant_id": get_user_tenant_id(user),
        "days": safe_days,
        **overview,
    }


def build_knowledge_rules_summary() -> dict[str, Any]:
    """MCP Resource：生成 8 学科全量知识规则摘要目录。"""
    by_subject: dict[str, list[dict[str, Any]]] = {}
    for r in OFFLINE_KNOWLEDGE_RULES:
        by_subject.setdefault(r.subject, []).append(
            {
                "rule_id": r.rule_id,
                "title": r.title,
                "best_method": r.best_method_name,
                "knowledge": list(r.associated_knowledge),
            }
        )
    return {
        "total_rules": len(OFFLINE_KNOWLEDGE_RULES),
        "subject_count": len(by_subject),
        "subjects": {subj: {"count": len(items), "rules": items} for subj, items in by_subject.items()},
    }


def build_system_status_resource() -> dict[str, Any]:
    """MCP Resource：系统运行模式与本地向量索引状态。"""
    settings = get_settings()
    return {
        "server": "ocr-wrongbook-mcp",
        "protocol_version": MCP_PROTOCOL_VERSION,
        "app_mode": settings.APP_MODE,
        "cache_backend": settings.CACHE_BACKEND,
        "queue_backend": settings.QUEUE_BACKEND,
        "vector_index": get_retriever().stats(),
    }


def build_tutor_prompt_text(subject: str, stem_text: str) -> str:
    """MCP Prompt：标准苏格拉底式错题辅导提示词模板。"""
    return (
        f"你是一位精通【{subject}】的高校辅导老师，请先调用 `search_wrong_questions` 和 "
        f"`diagnose_question_knowledge` 工具召回该学生的历史相似错题与考点规则，再围绕以下题干给出："
        "1）第一时间应联想到的知识点；2）所有可行解法与最推荐最优解；3）高频易错坑点与自检口诀。\n\n"
        f"【题干】\n{stem_text}"
    )


# ==================== 注册官方 MCP SDK v2 Server 实例 ====================

_KB_RULE_COUNT = get_rule_count()

mcp_server = MCPServer(
    name="ocr-wrongbook-mcp",
    instructions=(
        "轻量 OCR 试卷识别与错题归集平台标准 MCP 服务：提供错题本地向量语义检索、"
        f"艾宾浩斯到期错题召回、{_KB_RULE_COUNT} 类考点解法诊断、TF-IDF 同类题串联与学情概览只读工具。"
    ),
)


@mcp_server.tool(
    name="search_wrong_questions",
    description=f"基于本地 L2 归一化向量索引语义检索用户错题库与 {_KB_RULE_COUNT} 类知识规则库（亚毫秒级 RAG 召回）",
)
def tool_search_wrong_questions(query: str, subject: str = "", top_k: int = 5) -> str:
    """检索语义最接近的历史错题与考点规则。"""
    with SessionLocal() as db:
        user = resolve_local_mcp_user(db)
        data = execute_mcp_search_questions(db, user, query=query, subject=subject, top_k=top_k)
        return json.dumps(data, ensure_ascii=False, indent=2)


@mcp_server.tool(
    name="recall_due_reviews",
    description="按艾宾浩斯遗忘曲线召回当前用户今日到期（及即将到期）待复习错题列表",
)
def tool_recall_due_reviews(subject: str = "", limit: int = 5) -> str:
    """召回待复习错题供 AI 导师抽查巩固。"""
    with SessionLocal() as db:
        user = resolve_local_mcp_user(db)
        data = execute_mcp_recall_due_reviews(db, user, subject=subject, limit=limit)
        return json.dumps(data, ensure_ascii=False, indent=2)


@mcp_server.tool(
    name="diagnose_question_knowledge",
    description=f"结合 {_KB_RULE_COUNT} 类离线知识规则库与本地向量 RAG，对题目进行联想知识点、多解法与最优路径 5 维诊断",
)
def tool_diagnose_question_knowledge(subject: str, stem_text: str) -> str:
    """返回结构化 5 维解题诊断与 RAG 引用源。"""
    with SessionLocal() as db:
        user = resolve_local_mcp_user(db)
        data = execute_mcp_diagnose_question(db, user, subject=subject, stem_text=stem_text)
        return json.dumps(data, ensure_ascii=False, indent=2)


@mcp_server.tool(
    name="find_similar_wrong_questions",
    description="基于 TF-IDF 余弦相似度，在同科目错题库中检索指定错题的 Top-K 举一反三相似错题",
)
def tool_find_similar_wrong_questions(question_id: int, top_k: int = 3) -> str:
    """检索举一反三关联错题。"""
    with SessionLocal() as db:
        user = resolve_local_mcp_user(db)
        data = execute_mcp_find_similar(db, user, question_id=question_id, top_k=top_k)
        return json.dumps(data, ensure_ascii=False, indent=2)


@mcp_server.tool(
    name="get_learning_overview",
    description="获取用户学情看板摘要、薄弱知识点雷达图数据与错因分布",
)
def tool_get_learning_overview(days: int = 30) -> str:
    """返回学情分析汇总数据。"""
    with SessionLocal() as db:
        user = resolve_local_mcp_user(db)
        data = execute_mcp_learning_overview(db, user, days=days)
        return json.dumps(data, ensure_ascii=False, indent=2)


@mcp_server.resource(
    "wrongbook://knowledge-rules/summary",
    name="knowledge_rules_summary",
    description=f"平台内置 {len(get_covered_subjects())} 大学科 {_KB_RULE_COUNT} 类高频题型考点-解法知识规则目录",
    mime_type="application/json",
)
def resource_knowledge_rules_summary() -> str:
    return json.dumps(build_knowledge_rules_summary(), ensure_ascii=False, indent=2)


@mcp_server.resource(
    "wrongbook://system/status",
    name="system_status",
    description="错题平台运行模式、缓存后端与本地向量索引状态快照",
    mime_type="application/json",
)
def resource_system_status() -> str:
    return json.dumps(build_system_status_resource(), ensure_ascii=False, indent=2)


@mcp_server.prompt(
    name="tutor_wrong_question",
    description="标准苏格拉底式错题辅导提示词模板（引导 Agent 先召回历史错题再讲解最优解法）",
)
def prompt_tutor_wrong_question(subject: str, stem_text: str) -> str:
    return build_tutor_prompt_text(subject=subject, stem_text=stem_text)


if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio").strip().lower()
    if transport == "streamable-http":
        mcp_server.run(transport="streamable-http")
    elif transport == "sse":
        mcp_server.run(transport="sse")
    else:
        mcp_server.run(transport="stdio")
