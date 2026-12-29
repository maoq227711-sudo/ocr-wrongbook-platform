"""多租户实体表（tenants）ORM 模型与自动外键保障钩子。"""

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Integer, String, event, true as sa_true
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.core.time_utils import utcnow_naive
from app.infra.database import Base

DEFAULT_MAX_PAPERS_PER_USER = 200
DEFAULT_DAILY_OCR_QUOTA = 300
DEFAULT_MAX_ACTIVE_OCR_TASKS = 20


class Tenant(Base):
    """独立租户实体表：管理各学校/组织命名空间、配额上限、租户级邀请码与启停状态。"""

    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="默认租户")
    max_papers_per_user: Mapped[int] = mapped_column(Integer, nullable=False, default=DEFAULT_MAX_PAPERS_PER_USER)
    daily_ocr_quota: Mapped[int] = mapped_column(Integer, nullable=False, default=DEFAULT_DAILY_OCR_QUOTA)
    max_active_ocr_tasks: Mapped[int] = mapped_column(
        Integer, nullable=False, default=DEFAULT_MAX_ACTIVE_OCR_TASKS, server_default="20"
    )
    teacher_invite_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    allow_public_register: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=sa_true())
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=sa_true())
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)

    users = relationship("User", back_populates="tenant")


@event.listens_for(Session, "before_flush")
def _auto_ensure_tenants_for_new_users(session: Session, _flush_context: Any, _instances: Any) -> None:
    """在 flush 新增或修改 tenant_id 的用户前自动确保目标租户存在，兼顾外键强约束与平滑迁移。"""
    from sqlalchemy import inspect as sa_inspect

    from app.models.user import User

    pending_tenant_ids = {
        obj.id for obj in session.new if isinstance(obj, Tenant) and getattr(obj, "id", None)
    }
    needed_ids: set[str] = set()
    for obj in list(session.new):
        if isinstance(obj, User):
            tid = (getattr(obj, "tenant_id", None) or "default").strip().lower() or "default"
            obj.tenant_id = tid
            if tid not in pending_tenant_ids:
                needed_ids.add(tid)

    for obj in list(session.dirty):
        if isinstance(obj, User):
            state = sa_inspect(obj)
            if state.attrs.tenant_id.history.has_changes():
                tid = (getattr(obj, "tenant_id", None) or "default").strip().lower() or "default"
                obj.tenant_id = tid
                if tid not in pending_tenant_ids:
                    needed_ids.add(tid)

    if not needed_ids:
        return

    with session.no_autoflush:
        for tid in sorted(needed_ids):
            if session.get(Tenant, tid) is None:
                display = "默认租户" if tid == "default" else f"租户 {tid}"
                session.add(Tenant(id=tid, name=display))
