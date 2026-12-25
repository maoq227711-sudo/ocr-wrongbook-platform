"""系统可观测性与高并发监控路由（/api/v1/metrics/system）。"""

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.observability import metrics_collector
from app.core.rate_limit import rate_limiter
from app.core.response import ok
from app.core.security import get_current_user
from app.core.tenant import get_tenant_quota_snapshot
from app.infra.cache import get_cache
from app.infra.database import get_db
from app.models.ocr_task import OcrTask
from app.models.user import User
from app.services.vector_index import local_vector_index

router = APIRouter(prefix="/metrics", tags=["可观测监控"])


@router.get("/system", summary="获取实时系统性能、缓存命中率、多租户配额、向量索引与全链路追踪快照")
def get_system_metrics(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """汇总实时 QPS、P50/P95/P99 接口延迟、缓存命中率、多租户隔离配额、本地向量 RAG 统计与全链路追踪。"""
    settings = get_settings()
    snap = metrics_collector.snapshot()
    cache_stats = get_cache().stats()
    tenant_stats = get_tenant_quota_snapshot(db, current_user)
    vector_stats = local_vector_index.stats()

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
                "max_queue_depth": settings.OCR_MAX_QUEUE_DEPTH,
            },
            "http": snap,
            "cache": cache_stats,
            "tenant": tenant_stats,
            "vector_index": vector_stats,
            "rate_limit": {
                "enabled": settings.RATE_LIMIT_ENABLED,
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
