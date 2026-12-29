"""学情看板统计与教师端班级高频错题聚合路由（/api/v1/analytics），接入 Cache-Aside 缓存加速。"""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.response import BusinessException, ERR_FORBIDDEN, ok
from app.core.security import get_current_user, require_roles
from app.core.tenant import get_user_tenant_id
from app.infra.cache import get_cache
from app.infra.database import get_db
from app.models.user import User
from app.services.analytics_service import get_class_top_errors, get_personal_overview

router = APIRouter(prefix="/analytics", tags=["学情看板"])


def _assert_bypass_cache_allowed(bypass_cache: bool, current_user: User) -> None:
    """防止生产环境普通用户滥用 bypass_cache=true 穿透缓存打垮数据库。"""
    if bypass_cache and get_settings().is_production_mode and current_user.role != "admin":
        raise BusinessException(
            "生产环境仅管理员可使用 bypass_cache 绕过缓存直查数据库",
            code=ERR_FORBIDDEN,
            http_status=403,
        )


@router.get("/overview", summary="个人学情看板数据（支持 Cache-Aside 高并发缓存加速）")
def analytics_overview(
    days: int = Query(default=30, ge=7, le=90),
    bypass_cache: bool = Query(default=False, description="是否跳过缓存直查数据库（生产仅限管理员）"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """获取当前登录用户的综合错题统计图表数据，默认命中 120s 热点缓存。"""
    _assert_bypass_cache_allowed(bypass_cache, current_user)
    cache = get_cache()
    cache_key = f"analytics:overview:{current_user.id}:{days}"
    if not bypass_cache:
        cached = cache.get_json(cache_key)
        if cached is not None:
            return ok(cached)

    data = get_personal_overview(db=db, user_id=current_user.id, days=days)
    if not bypass_cache:
        cache.set_json(cache_key, data, ttl_seconds=120)
    return ok(data)


@router.get("/class-top-errors", summary="教师端：本租户班级高频错题 Top N 统计（多租户隔离 + 缓存加速）")
def analytics_class_top_errors(
    subject: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    bypass_cache: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("teacher", "admin")),
) -> dict:
    """教师仅可聚合所属租户学生高频错题排行（admin 可看全局），缓存键按租户命名空间严格隔离。"""
    _assert_bypass_cache_allowed(bypass_cache, current_user)
    cache = get_cache()
    tenant_scope = None if current_user.role == "admin" else get_user_tenant_id(current_user)
    tenant_key = tenant_scope or "GLOBAL"
    subj_key = (subject or "ALL").strip()
    cache_key = f"analytics:class_top:{tenant_key}:{subj_key}:{limit}"
    if not bypass_cache:
        cached = cache.get_json(cache_key)
        if cached is not None:
            return ok(cached)

    data = get_class_top_errors(db=db, subject=subject, limit=limit, tenant_id=tenant_scope)
    if not bypass_cache:
        cache.set_json(cache_key, data, ttl_seconds=120)
    return ok(data)
