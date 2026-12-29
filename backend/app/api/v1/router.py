"""API v1 总路由聚合，含系统健康检查接口。"""

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.v1 import admin, agent, analytics, auth, exports, files, mcp, metrics, ocr, papers, questions, reviews, tags
from app.core.config import get_settings
from app.core.response import ok
from app.infra.database import get_db

api_router = APIRouter(prefix="/api/v1")


@api_router.get("/health", tags=["系统监控"], summary="服务与依赖健康检查")
def health_check(db: Session = Depends(get_db)) -> dict:
    """检查数据库连通性、运行模式与 OCR 引擎可用状态。"""
    settings = get_settings()
    db_ok = True
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        db_ok = False

    ocr_ready = False
    try:
        import rapidocr_onnxruntime  # noqa: F401

        ocr_ready = True
    except Exception:
        ocr_ready = False

    formula_available = False
    try:
        import pix2text  # noqa: F401

        formula_available = True
    except Exception:
        formula_available = False

    return ok(
        {
            "app_name": settings.APP_NAME,
            "mode": settings.APP_MODE,
            "storage_backend": settings.STORAGE_BACKEND,
            "queue_backend": settings.QUEUE_BACKEND,
            "cache_backend": settings.CACHE_BACKEND,
            "db_ok": db_ok,
            "ocr_ready": ocr_ready,
            "formula_ocr_available": formula_available,
            "llm_helper_enabled": bool(settings.ENABLE_LLM_HELPER and settings.LLM_API_KEY),
        }
    )


api_router.include_router(auth.router)
api_router.include_router(tags.router)
api_router.include_router(papers.router)
api_router.include_router(ocr.router)
api_router.include_router(questions.router)
api_router.include_router(reviews.router)
api_router.include_router(exports.router)
api_router.include_router(analytics.router)
api_router.include_router(metrics.router)
api_router.include_router(mcp.router)
api_router.include_router(agent.router)
api_router.include_router(files.router)
api_router.include_router(admin.router)
