"""艾宾浩斯遗忘曲线今日复习队列与打卡路由（/api/v1/reviews）。"""

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.response import BusinessException, ERR_NOT_FOUND, ok
from app.core.security import assert_owner_or_admin, get_current_user, sign_file_url
from app.core.tenant import get_user_tenant_id
from app.core.time_utils import utcnow_naive
from app.infra.cache import invalidate_user_analytics_cache
from app.infra.database import get_db
from app.models.question import WrongQuestion
from app.models.review import ReviewLog
from app.models.user import User
from app.schemas.question_business import QuestionOut, ReviewSubmitRequest
from app.services.review_service import EBBINGHAUS_STAGES_DAYS, apply_review_result

router = APIRouter(prefix="/reviews", tags=["艾宾浩斯复习"])


@router.get("/today", summary="获取今日到期复习错题队列")
def get_today_reviews(
    subject: str | None = Query(default=None),
    include_upcoming: bool = Query(default=False, description="是否附带即将到期复习题用于预览"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """按到期时间升序返回今日待复习错题列表。"""
    now = utcnow_naive()
    stmt = select(WrongQuestion).where(
        WrongQuestion.user_id == current_user.id,
        WrongQuestion.deleted_at.is_(None),
    )
    if subject:
        stmt = stmt.where(WrongQuestion.subject == subject.strip())

    all_user_questions = list(db.scalars(stmt.order_by(WrongQuestion.next_review_at.asc())).all())
    due_questions = [q for q in all_user_questions if q.next_review_at <= now]
    upcoming_questions = [q for q in all_user_questions if q.next_review_at > now][:10]

    today_start = datetime.combine(now.date(), datetime.min.time())
    today_done_count = len(
        db.scalars(
            select(ReviewLog).where(
                ReviewLog.user_id == current_user.id,
                ReviewLog.reviewed_at >= today_start,
            )
        ).all()
    )

    tid = get_user_tenant_id(current_user)

    def _sign_q(q: WrongQuestion) -> dict:
        d = QuestionOut.model_validate(q).model_dump(mode="json")
        d["source_img_url"] = sign_file_url(d.get("source_img_url"), tenant_id=tid, user_id=q.user_id)
        return d

    data = {
        "due_count": len(due_questions),
        "today_done_count": today_done_count,
        "stages_days": EBBINGHAUS_STAGES_DAYS,
        "items": [_sign_q(q) for q in due_questions],
    }
    if include_upcoming:
        data["upcoming_items"] = [_sign_q(q) for q in upcoming_questions]
    return ok(data)


@router.post("/submit", summary="提交单题复习打卡结果（已掌握 / 仍不会）")
def submit_review(
    payload: ReviewSubmitRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """基于艾宾浩斯遗忘曲线更新错题下次复习时间与掌握度并写入打卡日志。"""
    question = db.get(WrongQuestion, payload.question_id)
    if question is None or question.deleted_at is not None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    log = apply_review_result(question=question, user_id=current_user.id, result=payload.result)
    db.add(log)
    db.commit()
    db.refresh(question)
    owner_user = question.user if getattr(question, "user", None) is not None else current_user
    owner_tid = get_user_tenant_id(owner_user)
    invalidate_user_analytics_cache(question.user_id, tenant_id=owner_tid)

    q_dict = QuestionOut.model_validate(question).model_dump(mode="json")
    q_dict["source_img_url"] = sign_file_url(
        q_dict.get("source_img_url"),
        tenant_id=owner_tid,
        user_id=question.user_id,
    )
    return ok(
        {
            "question": q_dict,
            "next_interval_days": EBBINGHAUS_STAGES_DAYS[question.review_stage],
        },
        message="打卡成功，复习计划已更新",
    )


@router.get("/history", summary="查看近期复习打卡历史")
def get_review_history(
    limit: int = Query(default=30, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """按时间倒序返回最近 N 条复习打卡日志。"""
    logs = list(
        db.scalars(
            select(ReviewLog)
            .where(ReviewLog.user_id == current_user.id)
            .order_by(ReviewLog.reviewed_at.desc())
            .limit(limit)
        ).all()
    )
    items = [
        {
            "id": log.id,
            "question_id": log.question_id,
            "result": log.result,
            "review_stage": log.review_stage,
            "reviewed_at": log.reviewed_at.isoformat(),
        }
        for log in logs
    ]
    return ok({"items": items})
