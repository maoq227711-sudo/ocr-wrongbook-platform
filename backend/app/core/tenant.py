"""多租户实体管理、强隔离作用域防线与动态资源配额模块（支持 SQLite 外键 + PostgreSQL 可选 RLS）。"""

from contextvars import ContextVar
from datetime import datetime, timedelta
import logging
import re
from typing import Any

from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session

from app.core.response import BusinessException, ERR_FORBIDDEN
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.tenant import DEFAULT_DAILY_OCR_QUOTA, DEFAULT_MAX_PAPERS_PER_USER, Tenant
from app.models.user import User

logger = logging.getLogger(__name__)

TENANT_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}$")

# 请求级 PostgreSQL RLS 上下文：(tenant_id, is_admin_bypass)，保障单请求内多次 commit() 开启新事务时自动重设
_PG_RLS_CONTEXT: ContextVar[tuple[str, bool] | None] = ContextVar("pg_rls_context", default=None)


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


def ensure_tenant_exists(db: Session, tenant_id: str, name: str | None = None) -> Tenant:
    """幂等确保指定租户实体在 tenants 表中存在，不存在时自动创建默认配额租户。"""
    tid = normalize_tenant_id(tenant_id)
    tenant = db.get(Tenant, tid)
    if tenant is None:
        tenant = Tenant(
            id=tid,
            name=(name or "").strip() or ("默认租户" if tid == "default" else f"租户 {tid}"),
            max_papers_per_user=DEFAULT_MAX_PAPERS_PER_USER,
            daily_ocr_quota=DEFAULT_DAILY_OCR_QUOTA,
            is_active=True,
        )
        db.add(tenant)
        db.flush()
    elif name and name.strip() and tenant.name in {"默认租户", f"租户 {tid}"}:
        tenant.name = name.strip()
        db.flush()
    return tenant


def assert_tenant_active(db: Session, tenant_id: str, auto_create: bool = False) -> Tenant | None:
    """校验目标租户是否处于启用状态；若租户已被管理员停用，立即抛出 403 阻断访问。"""
    tid = normalize_tenant_id(tenant_id)
    tenant = db.get(Tenant, tid)
    if tenant is None:
        if auto_create:
            tenant = ensure_tenant_exists(db, tid)
        else:
            return None
    if not tenant.is_active:
        raise BusinessException(
            f"所属租户（{tid}）已被停用，请联系管理员恢复权限",
            code=ERR_FORBIDDEN,
            http_status=403,
        )
    return tenant


def apply_tenant_user_scope(stmt: Any, user_model: type[User], current_user: User) -> Any:
    """统一租户级 ORM 查询防线：非管理员查询用户集合时强制注入 tenant_id 过滤条件，防止漏写 WHERE。"""
    if current_user.role == "admin":
        return stmt
    return stmt.where(user_model.tenant_id == get_user_tenant_id(current_user))


def _apply_pg_rls_vars(connection: Any, tenant_id: str, is_admin: bool) -> None:
    if is_admin:
        connection.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        connection.execute(text("SELECT set_config('app.current_tenant_id', '', true)"))
    else:
        connection.execute(text("SELECT set_config('app.rls_bypass', 'off', true)"))
        connection.execute(text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": tenant_id})


@event.listens_for(Session, "after_begin")
def _reapply_pg_tenant_context_on_new_tx(_session: Session, _transaction: Any, connection: Any) -> None:
    """在单请求内 commit() 后开启新事务时，自动续设 PostgreSQL RLS 事务级上下文防失效。"""
    if connection.dialect.name != "postgresql":
        return
    ctx = _PG_RLS_CONTEXT.get()
    if ctx is None:
        return
    tid, is_admin = ctx
    try:
        _apply_pg_rls_vars(connection, tid, is_admin)
    except Exception as exc:
        logger.warning("新事务续设 PostgreSQL RLS 租户上下文失败: %s", exc)


def set_pg_tenant_context(db: Session, tenant_id: str, is_admin: bool = False) -> None:
    """在 PostgreSQL 会话中设置事务级 RLS 上下文（管理员启用 app.rls_bypass=on，SQLite 下自动跳过）。"""
    tid = normalize_tenant_id(tenant_id)
    _PG_RLS_CONTEXT.set((tid, bool(is_admin)))
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    try:
        _apply_pg_rls_vars(db, tid, bool(is_admin))
    except Exception as exc:
        logger.warning("设置 PostgreSQL RLS 租户上下文失败（不影响逻辑隔离）: %s", exc)


def check_paper_quota(db: Session, user: User) -> None:
    """按 tenants 实体表动态配额校验当前用户试卷上传上限，防止单租户异常写入耗尽磁盘。"""
    if user.role == "admin":
        return
    tid = get_user_tenant_id(user)
    tenant = assert_tenant_active(db, tid, auto_create=True)
    max_papers = int(tenant.max_papers_per_user) if tenant is not None else DEFAULT_MAX_PAPERS_PER_USER
    count = int(db.scalar(select(func.count(ExamPaper.id)).where(ExamPaper.user_id == user.id)) or 0)
    if count >= max_papers:
        raise BusinessException(
            f"当前账号所属租户（{tid}）试卷存储配额已满（上限 {max_papers} 份），请清理旧试卷后重试",
            code=ERR_FORBIDDEN,
            http_status=429,
        )


def get_tenant_quota_snapshot(db: Session, user: User) -> dict[str, Any]:
    """汇总当前登录用户所属租户的实体状态、隔离模式与动态配额使用情况（供监控台展示）。"""
    tenant_id = get_user_tenant_id(user)
    tenant = ensure_tenant_exists(db, tenant_id)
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
        "tenant_name": tenant.name,
        "tenant_active": bool(tenant.is_active),
        "tenant_user_count": tenant_users,
        "isolation_mode": "tenant_entity_fk_rbac",
        "papers_used": user_papers,
        "papers_quota": int(tenant.max_papers_per_user),
        "daily_ocr_used": daily_ocr,
        "daily_ocr_quota": int(tenant.daily_ocr_quota),
    }
