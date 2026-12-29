"""管理员运维与治理后台路由（/api/v1/admin）：租户配额/邀请码管控、用户启停/改角色/重置密码与审计日志查询。"""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.auth_state import login_lockout_guard
from app.core.response import BusinessException, ERR_CONFLICT, ERR_NOT_FOUND, ERR_VALIDATION, ok
from app.core.security import hash_password, require_roles
from app.core.tenant import normalize_tenant_id
from app.infra.cache import invalidate_user_analytics_cache
from app.infra.database import get_db
from app.models.audit_log import AuditLog
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.question import WrongQuestion
from app.models.tenant import (
    DEFAULT_DAILY_OCR_QUOTA,
    DEFAULT_MAX_ACTIVE_OCR_TASKS,
    DEFAULT_MAX_PAPERS_PER_USER,
    Tenant,
)
from app.models.user import User
from app.schemas.auth import _check_bcrypt_utf8_len
from app.services.audit_service import record_audit_log

router = APIRouter(prefix="/admin", tags=["运营管理后台"])


class AdminTenantCreateRequest(BaseModel):
    """管理员创建新租户入参。"""

    id: str = Field(..., min_length=1, max_length=63, description="租户唯一标识")
    name: str = Field(..., min_length=1, max_length=128, description="学校/机构名称")
    max_papers_per_user: int = Field(default=DEFAULT_MAX_PAPERS_PER_USER, ge=1, le=10000)
    daily_ocr_quota: int = Field(default=DEFAULT_DAILY_OCR_QUOTA, ge=1, le=100000)
    max_active_ocr_tasks: int = Field(default=DEFAULT_MAX_ACTIVE_OCR_TASKS, ge=1, le=500)
    teacher_invite_code: Optional[str] = Field(default=None, max_length=64, description="该租户专属教师邀请码")
    allow_public_register: bool = Field(default=True, description="是否开放公开自助注册")
    is_active: bool = Field(default=True, description="是否立即启用")


class AdminTenantUpdateRequest(BaseModel):
    """管理员调整租户配置入参。"""

    name: Optional[str] = Field(default=None, min_length=1, max_length=128)
    max_papers_per_user: Optional[int] = Field(default=None, ge=1, le=10000)
    daily_ocr_quota: Optional[int] = Field(default=None, ge=1, le=100000)
    max_active_ocr_tasks: Optional[int] = Field(default=None, ge=1, le=500)
    teacher_invite_code: Optional[str] = Field(default=None, max_length=64)
    allow_public_register: Optional[bool] = None
    is_active: Optional[bool] = None


class AdminUserUpdateRequest(BaseModel):
    """管理员管控用户状态、角色、归属租户或重置密码入参。"""

    display_name: Optional[str] = Field(default=None, min_length=1, max_length=64)
    role: Optional[Literal["student", "teacher", "admin"]] = None
    tenant_id: Optional[str] = Field(default=None, min_length=1, max_length=63)
    is_active: Optional[bool] = None
    new_password: Optional[str] = Field(default=None, min_length=6, max_length=64)

    @field_validator("new_password")
    @classmethod
    def validate_pwd(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            return _check_bcrypt_utf8_len(v)
        return v


def _serialize_tenant(db: Session, t: Tenant) -> dict:
    user_cnt = int(db.scalar(select(func.count(User.id)).where(User.tenant_id == t.id)) or 0)
    active_ocr = int(
        db.scalar(
            select(func.count(OcrTask.id))
            .join(User, User.id == OcrTask.user_id)
            .where(User.tenant_id == t.id, OcrTask.status.in_(["PENDING", "PROCESSING"]))
        )
        or 0
    )
    return {
        "id": t.id,
        "name": t.name,
        "max_papers_per_user": t.max_papers_per_user,
        "daily_ocr_quota": t.daily_ocr_quota,
        "max_active_ocr_tasks": t.max_active_ocr_tasks,
        "has_teacher_invite_code": bool((t.teacher_invite_code or "").strip()),
        "teacher_invite_code": t.teacher_invite_code or "",
        "allow_public_register": bool(t.allow_public_register),
        "is_active": bool(t.is_active),
        "user_count": user_cnt,
        "active_ocr_tasks": active_ocr,
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }


@router.get("/tenants", summary="管理员：分页查询全部租户实体与实时配额占用")
def admin_list_tenants(
    keyword: str | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles("admin")),
) -> dict:
    stmt = select(Tenant).order_by(Tenant.created_at.asc())
    if is_active is not None:
        stmt = stmt.where(Tenant.is_active == is_active)
    if keyword and keyword.strip():
        kw = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(Tenant.id.ilike(kw), Tenant.name.ilike(kw)))
    tenants = list(db.scalars(stmt).all())
    return ok({"items": [_serialize_tenant(db, t) for t in tenants], "total": len(tenants)})


@router.post("/tenants", summary="管理员：创建独立学校/机构租户")
def admin_create_tenant(
    payload: AdminTenantCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles("admin")),
) -> dict:
    tid = normalize_tenant_id(payload.id, strict=True)
    if db.get(Tenant, tid) is not None:
        raise BusinessException(f"租户标识（{tid}）已存在", code=ERR_CONFLICT, http_status=409)

    tenant = Tenant(
        id=tid,
        name=payload.name.strip(),
        max_papers_per_user=payload.max_papers_per_user,
        daily_ocr_quota=payload.daily_ocr_quota,
        max_active_ocr_tasks=payload.max_active_ocr_tasks,
        teacher_invite_code=(payload.teacher_invite_code or "").strip() or None,
        allow_public_register=payload.allow_public_register,
        is_active=payload.is_active,
    )
    db.add(tenant)
    record_audit_log(
        db,
        actor=admin,
        action="tenant.create",
        resource_type="tenant",
        resource_id=tid,
        tenant_id=tid,
        detail={
            "name": tenant.name,
            "daily_ocr_quota": tenant.daily_ocr_quota,
            "max_active_ocr_tasks": tenant.max_active_ocr_tasks,
            "allow_public_register": tenant.allow_public_register,
        },
        request=request,
    )
    db.commit()
    db.refresh(tenant)
    return ok(_serialize_tenant(db, tenant), message="租户创建成功")


@router.patch("/tenants/{tenant_id}", summary="管理员：更新租户启停状态、动态配额与租户级教师邀请码")
def admin_update_tenant(
    tenant_id: str,
    payload: AdminTenantUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles("admin")),
) -> dict:
    tid = normalize_tenant_id(tenant_id, strict=True)
    tenant = db.get(Tenant, tid)
    if tenant is None:
        raise BusinessException(f"租户（{tid}）不存在", code=ERR_NOT_FOUND, http_status=404)
    if tid == "default" and payload.is_active is False:
        raise BusinessException("禁止停用系统默认租户 default", code=ERR_VALIDATION, http_status=400)

    changes: dict[str, object] = {}
    if payload.name is not None:
        tenant.name = payload.name.strip()
        changes["name"] = tenant.name
    if payload.max_papers_per_user is not None:
        tenant.max_papers_per_user = payload.max_papers_per_user
        changes["max_papers_per_user"] = tenant.max_papers_per_user
    if payload.daily_ocr_quota is not None:
        tenant.daily_ocr_quota = payload.daily_ocr_quota
        changes["daily_ocr_quota"] = tenant.daily_ocr_quota
    if payload.max_active_ocr_tasks is not None:
        tenant.max_active_ocr_tasks = payload.max_active_ocr_tasks
        changes["max_active_ocr_tasks"] = tenant.max_active_ocr_tasks
    if payload.teacher_invite_code is not None:
        tenant.teacher_invite_code = payload.teacher_invite_code.strip() or None
        changes["teacher_invite_code_updated"] = True
    if payload.allow_public_register is not None:
        tenant.allow_public_register = payload.allow_public_register
        changes["allow_public_register"] = tenant.allow_public_register
    if payload.is_active is not None:
        tenant.is_active = payload.is_active
        changes["is_active"] = tenant.is_active

    record_audit_log(
        db,
        actor=admin,
        action="tenant.update",
        resource_type="tenant",
        resource_id=tid,
        tenant_id=tid,
        detail=changes,
        request=request,
    )
    db.commit()
    db.refresh(tenant)
    return ok(_serialize_tenant(db, tenant), message="租户配置已更新")


@router.get("/users", summary="管理员：按租户/角色/关键词分页查询平台用户")
def admin_list_users(
    tenant_id: str | None = Query(default=None),
    role: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles("admin")),
) -> dict:
    stmt = select(User)
    count_stmt = select(func.count(User.id))
    if tenant_id and tenant_id.strip():
        tid = normalize_tenant_id(tenant_id, strict=True)
        stmt = stmt.where(User.tenant_id == tid)
        count_stmt = count_stmt.where(User.tenant_id == tid)
    if role and role.strip():
        stmt = stmt.where(User.role == role.strip())
        count_stmt = count_stmt.where(User.role == role.strip())
    if keyword and keyword.strip():
        kw = f"%{keyword.strip()}%"
        cond = or_(User.username.ilike(kw), User.display_name.ilike(kw))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    total = int(db.scalar(count_stmt) or 0)
    rows = list(db.scalars(stmt.order_by(User.id.desc()).offset((page - 1) * page_size).limit(page_size)).all())
    items = []
    for u in rows:
        paper_cnt = int(db.scalar(select(func.count(ExamPaper.id)).where(ExamPaper.user_id == u.id)) or 0)
        q_cnt = int(
            db.scalar(
                select(func.count(WrongQuestion.id)).where(
                    WrongQuestion.user_id == u.id,
                    WrongQuestion.deleted_at.is_(None),
                )
            )
            or 0
        )
        items.append(
            {
                "id": u.id,
                "username": u.username,
                "display_name": u.display_name,
                "role": u.role,
                "tenant_id": u.tenant_id,
                "is_active": bool(getattr(u, "is_active", True)),
                "paper_count": paper_cnt,
                "question_count": q_cnt,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
        )
    return ok({"items": items, "total": total, "page": page, "page_size": page_size})


@router.patch("/users/{user_id}", summary="管理员：修改用户角色、启用/禁用、迁移租户或重置密码")
def admin_update_user(
    user_id: int,
    payload: AdminUserUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles("admin")),
) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise BusinessException("目标用户不存在", code=ERR_NOT_FOUND, http_status=404)
    if user.id == admin.id and payload.is_active is False:
        raise BusinessException("不能禁用当前登录的管理员账号", code=ERR_VALIDATION, http_status=400)
    if user.id == admin.id and payload.role is not None and payload.role != "admin":
        raise BusinessException("不能降级当前登录管理员自身角色", code=ERR_VALIDATION, http_status=400)

    changes: dict[str, object] = {}
    old_tid = user.tenant_id
    if payload.display_name is not None:
        user.display_name = payload.display_name.strip()
        changes["display_name"] = user.display_name
    if payload.role is not None:
        user.role = payload.role
        changes["role"] = user.role
    if payload.tenant_id is not None:
        new_tid = normalize_tenant_id(payload.tenant_id, strict=True)
        if db.get(Tenant, new_tid) is None:
            raise BusinessException(f"目标租户（{new_tid}）不存在", code=ERR_NOT_FOUND, http_status=404)
        user.tenant_id = new_tid
        changes["tenant_id"] = new_tid
    if payload.is_active is not None:
        user.is_active = payload.is_active
        changes["is_active"] = user.is_active
    if payload.new_password is not None:
        user.password_hash = hash_password(payload.new_password)
        login_lockout_guard.clear_failures(user.username)
        changes["password_reset"] = True

    record_audit_log(
        db,
        actor=admin,
        action="user.update",
        resource_type="user",
        resource_id=user.id,
        tenant_id=user.tenant_id,
        detail=changes,
        request=request,
    )
    db.commit()
    db.refresh(user)
    if "tenant_id" in changes and old_tid != user.tenant_id:
        invalidate_user_analytics_cache(user.id, tenant_id=old_tid)
        invalidate_user_analytics_cache(user.id, tenant_id=user.tenant_id)
    return ok(
        {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name,
            "role": user.role,
            "tenant_id": user.tenant_id,
            "is_active": bool(user.is_active),
        },
        message="用户信息已更新",
    )


@router.get("/audit-logs", summary="管理员：查询平台操作审计日志")
def admin_list_audit_logs(
    tenant_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    actor_username: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles("admin")),
) -> dict:
    stmt = select(AuditLog)
    count_stmt = select(func.count(AuditLog.id))
    if tenant_id and tenant_id.strip():
        tid = normalize_tenant_id(tenant_id, strict=True)
        stmt = stmt.where(AuditLog.tenant_id == tid)
        count_stmt = count_stmt.where(AuditLog.tenant_id == tid)
    if action and action.strip():
        stmt = stmt.where(AuditLog.action == action.strip())
        count_stmt = count_stmt.where(AuditLog.action == action.strip())
    if actor_username and actor_username.strip():
        stmt = stmt.where(AuditLog.actor_username == actor_username.strip())
        count_stmt = count_stmt.where(AuditLog.actor_username == actor_username.strip())

    total = int(db.scalar(count_stmt) or 0)
    rows = list(db.scalars(stmt.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size)).all())
    items = [
        {
            "id": row.id,
            "actor_user_id": row.actor_user_id,
            "actor_username": row.actor_username,
            "actor_role": row.actor_role,
            "tenant_id": row.tenant_id,
            "action": row.action,
            "resource_type": row.resource_type,
            "resource_id": row.resource_id,
            "detail": row.detail_json,
            "ip_address": row.ip_address,
            "request_id": row.request_id,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]
    return ok({"items": items, "total": total, "page": page, "page_size": page_size})
