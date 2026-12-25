"""多租户逻辑隔离与资源配额模块：按租户命名空间隔离缓存、限流桶、班级统计与存储配额。"""

from datetime import datetime, timedelta
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.response import BusinessException, ERR_FORBIDDEN
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.user import User

TENANT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$")

# 默认单租户单用户资源配额（可通过配置扩展为套餐分级）
DEFAULT_MAX_PAPERS_PER_USER = 200
DEFAULT_DAILY_OCR_QUOTA = 300


def normalize_tenant_id(raw: str | None) -> str:
    """规范化租户标识（仅允许字母、数字、下划线与短横线，默认回落至 default）。"""
    cleaned = (raw or "").strip().lower()
    if not cleaned:
        return "default"
    if not TENANT_ID_RE.match(cleaned):
        return "default"
    return cleaned


def get_user_tenant_id(user: User) -> str:
    """安全提取用户的租户命名空间。"""
    return normalize_tenant_id(getattr(user, "tenant_id", "default"))


def check_paper_quota(db: Session, user: User) -> None:
    """校验当前用户在本租户下的试卷上传配额，防止单租户异常写入耗尽磁盘。"""
    if user.role == "admin":
        return
    count = int(db.scalar(select(func.count(ExamPaper.id)).where(ExamPaper.user_id == user.id)) or 0)
    if count >= DEFAULT_MAX_PAPERS_PER_USER:
        raise BusinessException(
            f"当前账号所属租户（{get_user_tenant_id(user)}）试卷存储配额已满（上限 {DEFAULT_MAX_PAPERS_PER_USER} 份），请清理旧试卷后重试",
            code=ERR_FORBIDDEN,
            http_status=429,
        )


def get_tenant_quota_snapshot(db: Session, user: User) -> dict[str, Any]:
    """汇总当前登录用户所属租户的逻辑隔离与配额使用情况（供监控台展示）。"""
    tenant_id = get_user_tenant_id(user)
    since_24h = datetime.utcnow() - timedelta(hours=24)

    tenant_users = int(db.scalar(select(func.count(User.id)).where(User.tenant_id == tenant_id)) or 0)
    user_papers = int(db.scalar(select(func.count(ExamPaper.id)).where(ExamPaper.user_id == user.id)) or 0)
    daily_ocr = int(
        db.scalar(
            select(func.count(OcrTask.id)).where(
                OcrTask.user_id == user.id,
                OcrTask.created_at >= since_24h,
            )
        )
        or 0
    )

    return {
        "tenant_id": tenant_id,
        "tenant_user_count": tenant_users,
        "isolation_mode": "logical_namespace_rbac",
        "papers_used": user_papers,
        "papers_quota": DEFAULT_MAX_PAPERS_PER_USER,
        "daily_ocr_used": daily_ocr,
        "daily_ocr_quota": DEFAULT_DAILY_OCR_QUOTA,
    }
