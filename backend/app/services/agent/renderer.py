"""多模态原题图文卡片回表、实存防越权签名与无幻觉溯源回答渲染。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import sign_file_url
from app.core.tenant import get_user_tenant_id
from app.models.question import WrongQuestion
from app.models.user import User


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
    stmt = select(WrongQuestion).where(
        WrongQuestion.id.in_(qids),
        WrongQuestion.deleted_at.is_(None),
    )
    if user.role != "admin":
        stmt = stmt.where(WrongQuestion.user_id == user.id)
    rows = {q.id: q for q in db.scalars(stmt).all()}

    tid = get_user_tenant_id(user)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cards: list[dict[str, Any]] = []
    for qid in qids:
        q = rows.get(qid)
        if q is None:
            continue
        meta = ordered_meta[qid]
        signed_img = sign_file_url(q.source_img_url, tenant_id=tid, user_id=q.user_id)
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
