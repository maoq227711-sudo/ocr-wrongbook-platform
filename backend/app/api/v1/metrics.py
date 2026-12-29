"""系统可观测性与高并发监控路由（/api/v1/metrics/system）。"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.observability import PROMETHEUS_CONTENT_TYPE, metrics_collector
from app.core.rate_limit import _is_trusted_proxy, _parse_trusted_networks, extract_client_ip, rate_limiter
from app.core.response import BusinessException, ERR_FORBIDDEN, ok
from app.core.security import bearer_scheme, decode_access_token, get_current_user, require_roles
from app.core.tenant import get_tenant_quota_snapshot
from app.infra.cache import get_cache
from app.infra.database import get_db
from app.models.ocr_task import OcrTask
from app.models.user import User
from app.services.langchain_agent import agent_memory_store
from app.services.vector_index import get_retriever

router = APIRouter(prefix="/metrics", tags=["可观测监控"])


def assert_prometheus_scrape_allowed(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = None,
) -> None:
    """限制 Prometheus 指标端点仅允许受信任内网/本机抓取或管理员凭 Bearer Token 访问。"""
    client_ip = extract_client_ip(request)
    if client_ip in {"testclient", "127.0.0.1", "::1", "localhost"}:
        return
    networks = _parse_trusted_networks(get_settings().TRUSTED_PROXY_IPS)
    if _is_trusted_proxy(client_ip, networks):
        return
    if credentials and credentials.credentials:
        claims = decode_access_token(credentials.credentials)
        if claims.get("role") == "admin":
            sub = claims.get("sub")
            if sub and str(sub).isdigit():
                from app.core.tenant import pg_auth_lookup_context
                from app.infra.database import SessionLocal

                with SessionLocal() as check_db:
                    with pg_auth_lookup_context(check_db):
                        adm = check_db.get(User, int(sub))
                    if adm is not None and getattr(adm, "is_active", True) and adm.role == "admin":
                        return
    raise BusinessException("Prometheus 监控端点仅限内网抓取或管理员访问", code=ERR_FORBIDDEN, http_status=403)


@router.get("/prometheus", summary="导出标准 Prometheus Text 0.0.4 格式监控指标")
def get_prometheus_metrics(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> PlainTextResponse:
    """供内网 Prometheus Server / Grafana 直接抓取或管理员访问的标准文本指标端点。"""
    assert_prometheus_scrape_allowed(request, credentials)
    text_body = metrics_collector.render_prometheus(
        cache_stats=get_cache().stats(),
        rate_limit_blocked=rate_limiter.blocked_total,
    )
    return PlainTextResponse(content=text_body, media_type=PROMETHEUS_CONTENT_TYPE)


@router.get("/quota", summary="获取当前登录用户所属租户的个人配额与在途队列快照")
def get_my_tenant_quota(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """面向普通登录用户的轻量配额接口，仅返回本人所属租户配额，不暴露全局请求追踪或服务器资源。"""
    return ok(get_tenant_quota_snapshot(db, current_user))


@router.get("/system", summary="获取实时系统性能、缓存命中率、多租户配额、向量索引与全链路追踪快照（仅管理员）")
def get_system_metrics(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("admin")),
) -> dict:
    """汇总实时 QPS、P50/P95/P99 接口延迟、缓存命中率、多租户隔离配额、本地向量 RAG 统计与全链路追踪。"""
    settings = get_settings()
    snap = metrics_collector.snapshot()
    cache_stats = get_cache().stats()
    tenant_stats = get_tenant_quota_snapshot(db, current_user)
    vector_stats = get_retriever().stats()

    # 统计数据库内各状态 OCR 任务数量（队列积压与成功率监控）
    rows = db.execute(select(OcrTask.status, func.count(OcrTask.id)).group_by(OcrTask.status)).all()
    status_counts = {str(status): int(cnt) for status, cnt in rows}
    pending = status_counts.get("PENDING", 0)
    processing = status_counts.get("PROCESSING", 0)
    success = status_counts.get("SUCCESS", 0)
    failed = status_counts.get("FAILED", 0)
    finished = success + failed
    success_rate = round((success / finished) * 100.0, 2) if finished > 0 else 100.0

    avg_latency = db.scalar(select(func.avg(OcrTask.latency_ms)).where(OcrTask.status == "SUCCESS"))

    return ok(
        {
            "runtime": {
                "app_mode": settings.APP_MODE,
                "cache_backend": settings.CACHE_BACKEND,
                "queue_backend": settings.QUEUE_BACKEND,
                "storage_backend": settings.STORAGE_BACKEND,
                "agent_memory_backend": agent_memory_store.backend_name,
                "max_queue_depth": settings.OCR_MAX_QUEUE_DEPTH,
            },
            "http": snap,
            "cache": cache_stats,
            "tenant": tenant_stats,
            "vector_index": vector_stats,
            "rate_limit": {
                "enabled": settings.RATE_LIMIT_ENABLED,
                "backend": rate_limiter.backend_name,
                "blocked_total": rate_limiter.blocked_total,
            },
            "ocr_queue": {
                "pending": pending,
                "processing": processing,
                "active_depth": pending + processing,
                "success": success,
                "failed": failed,
                "success_rate_percent": success_rate,
                "avg_latency_ms": round(float(avg_latency), 1) if avg_latency is not None else 0.0,
            },
        }
    )
