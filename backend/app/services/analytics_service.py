"""学情数据分析服务：个人 30 天趋势/薄弱知识点雷达/错因分布 + 教师全班高频错题 Top N 聚合。"""

from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time_utils import utcnow_naive
from app.models.question import WrongQuestion
from app.models.review import ReviewLog
from app.services.export_service import ERROR_REASON_LABELS


def get_personal_overview(db: Session, user_id: int, days: int = 30) -> dict:
    """计算指定用户近 N 天学情看板统计指标。"""
    now = utcnow_naive()
    start_date = (now - timedelta(days=days - 1)).date()

    questions = list(
        db.scalars(
            select(WrongQuestion).where(
                WrongQuestion.user_id == user_id,
                WrongQuestion.deleted_at.is_(None),
            )
        ).all()
    )
    logs = list(
        db.scalars(
            select(ReviewLog).where(
                ReviewLog.user_id == user_id,
                ReviewLog.reviewed_at >= datetime.combine(start_date, datetime.min.time()),
            )
        ).all()
    )

    total_questions = len(questions)
    today_due_count = sum(1 for q in questions if q.next_review_at <= now)
    mastered_count = sum(1 for q in questions if q.mastery_level >= 4)
    avg_mastery = round(sum(q.mastery_level for q in questions) / total_questions, 2) if total_questions else 0.0

    # 1. 近 N 天每日新增错题与复习打卡趋势
    daily_added: dict[str, int] = defaultdict(int)
    daily_reviewed: dict[str, int] = defaultdict(int)
    daily_pass: dict[str, int] = defaultdict(int)

    for q in questions:
        d = q.created_at.date()
        if d >= start_date:
            daily_added[d.isoformat()] += 1

    for log in logs:
        d_str = log.reviewed_at.date().isoformat()
        daily_reviewed[d_str] += 1
        if log.result == "pass":
            daily_pass[d_str] += 1

    daily_trend: list[dict] = []
    for offset in range(days):
        day_str = (start_date + timedelta(days=offset)).isoformat()
        daily_trend.append(
            {
                "date": day_str,
                "added_count": daily_added.get(day_str, 0),
                "reviewed_count": daily_reviewed.get(day_str, 0),
                "pass_count": daily_pass.get(day_str, 0),
            }
        )

    # 2. 知识点薄弱度雷达（结合错误频次与低掌握度综合计算薄弱分）
    tag_stats: dict[tuple[str, str], dict] = {}
    for q in questions:
        tag_list = q.tags or []
        if not tag_list:
            key = (q.subject, f"{q.subject}·未分类")
            entry = tag_stats.setdefault(key, {"wrong_sum": 0, "mastery_sum": 0, "count": 0})
            entry["wrong_sum"] += q.wrong_count
            entry["mastery_sum"] += q.mastery_level
            entry["count"] += 1
        else:
            for tag in tag_list:
                key = (q.subject, tag.name)
                entry = tag_stats.setdefault(key, {"wrong_sum": 0, "mastery_sum": 0, "count": 0})
                entry["wrong_sum"] += q.wrong_count
                entry["mastery_sum"] += q.mastery_level
                entry["count"] += 1

    knowledge_radar: list[dict] = []
    for (subject, tag_name), st in tag_stats.items():
        avg_m = st["mastery_sum"] / st["count"]
        # 薄弱指数（越高越需要重点攻克）
        weakness = round(st["wrong_sum"] * (6.0 - avg_m), 2)
        knowledge_radar.append(
            {
                "subject": subject,
                "name": tag_name,
                "question_count": st["count"],
                "wrong_total": st["wrong_sum"],
                "avg_mastery": round(avg_m, 2),
                "weakness_score": weakness,
            }
        )
    knowledge_radar.sort(key=lambda item: item["weakness_score"], reverse=True)

    # 3. 错因分布统计
    reason_counter: dict[str, int] = defaultdict(int)
    for q in questions:
        reason_counter[q.error_reason] += 1
    error_reason_distribution = [
        {"code": code, "label": ERROR_REASON_LABELS.get(code, code), "count": cnt}
        for code, cnt in sorted(reason_counter.items(), key=lambda x: x[1], reverse=True)
    ]

    # 4. 学科分布统计
    subject_stats: dict[str, dict] = defaultdict(lambda: {"count": 0, "mastery_sum": 0, "wrong_sum": 0})
    for q in questions:
        s = subject_stats[q.subject]
        s["count"] += 1
        s["mastery_sum"] += q.mastery_level
        s["wrong_sum"] += q.wrong_count
    subject_distribution = [
        {
            "subject": subj,
            "count": st["count"],
            "wrong_total": st["wrong_sum"],
            "avg_mastery": round(st["mastery_sum"] / st["count"], 2),
        }
        for subj, st in sorted(subject_stats.items(), key=lambda x: x[1]["count"], reverse=True)
    ]

    return {
        "summary": {
            "total_questions": total_questions,
            "today_due_count": today_due_count,
            "mastered_count": mastered_count,
            "total_reviews": len(logs),
            "avg_mastery": avg_mastery,
        },
        "daily_trend": daily_trend,
        "knowledge_radar": knowledge_radar[:8],
        "error_reason_distribution": error_reason_distribution,
        "subject_distribution": subject_distribution,
    }


def get_class_top_errors(
    db: Session,
    subject: str | None = None,
    limit: int = 20,
    tenant_id: str | None = None,
) -> dict:
    """教师/管理员端：聚合本租户（或管理员全平台）高频错题 Top N，严格防止跨租户数据串读。"""
    from app.models.user import User

    stmt = select(WrongQuestion).where(WrongQuestion.deleted_at.is_(None))
    if tenant_id:
        stmt = stmt.join(User, WrongQuestion.user_id == User.id).where(User.tenant_id == tenant_id)
    if subject:
        stmt = stmt.where(WrongQuestion.subject == subject.strip())
    all_questions = list(db.scalars(stmt).all())

    # 按 (学科, 标准化题干前缀) 聚合跨学生同题错误频次
    grouped: dict[tuple[str, str], dict] = {}
    for q in all_questions:
        norm_key = (q.normalized_stem or q.stem_text)[:80]
        group_key = (q.subject, norm_key)
        if group_key not in grouped:
            grouped[group_key] = {
                "representative_id": q.id,
                "subject": q.subject,
                "question_type": q.question_type,
                "stem_text": q.stem_text,
                "answer_text": q.answer_text,
                "tags": [t.name for t in q.tags],
                "total_wrong_count": q.wrong_count,
                "student_ids": {q.user_id},
                "avg_mastery_sum": q.mastery_level,
                "record_count": 1,
            }
        else:
            g = grouped[group_key]
            g["total_wrong_count"] += q.wrong_count
            g["student_ids"].add(q.user_id)
            g["avg_mastery_sum"] += q.mastery_level
            g["record_count"] += 1

    ranked = sorted(
        grouped.values(),
        key=lambda item: (item["total_wrong_count"], len(item["student_ids"])),
        reverse=True,
    )[:limit]

    items = [
        {
            "question_id": item["representative_id"],
            "subject": item["subject"],
            "question_type": item["question_type"],
            "stem_text": item["stem_text"],
            "answer_text": item["answer_text"],
            "tags": item["tags"],
            "total_wrong_count": item["total_wrong_count"],
            "student_count": len(item["student_ids"]),
            "avg_mastery": round(item["avg_mastery_sum"] / item["record_count"], 2),
        }
        for item in ranked
    ]

    return {
        "total_records": len(all_questions),
        "items": items,
        "question_ids": [i["question_id"] for i in items],
    }
