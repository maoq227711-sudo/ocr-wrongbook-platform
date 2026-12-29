"""FastAPI 应用主入口：注册路由、CORS 策略、全局统一异常处理与生命周期钩子。"""

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.v1.metrics import assert_prometheus_scrape_allowed
from app.api.v1.router import api_router
from app.core.config import PROJECT_ROOT, get_settings
from app.core.logging_config import configure_structured_logging
from app.core.observability import (
    PROMETHEUS_CONTENT_TYPE,
    ObservabilityMiddleware,
    mark_current_worker_dead,
    metrics_collector,
)
from app.core.rate_limit import rate_limiter
from app.core.response import (
    BusinessException,
    ERR_INTERNAL,
    ERR_NOT_FOUND,
    ERR_VALIDATION,
)
from app.core.security import bearer_scheme
from app.core.tenant import reset_pg_tenant_context
from app.infra.cache import get_cache
from app.infra.task_queue import LocalThreadQueue, get_task_queue

logger = logging.getLogger(__name__)


class PgTenantContextResetMiddleware:
    """纯 ASGI 请求级租户上下文清理中间件：无论请求正常返回或抛出异常，确保结束后复位 ContextVar 防串号。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        reset_pg_tenant_context()
        try:
            await self.app(scope, receive, send)
        finally:
            reset_pg_tenant_context()


class EdgeStaticCacheMiddleware:
    """纯 ASGI 静态资源边缘/CDN 缓存响应头中间件：避免 BaseHTTPMiddleware 对 SSE 流式响应与上下文传播的副作用。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")

        async def send_wrapper(message: Message) -> None:
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 200))
                headers = MutableHeaders(scope=message)
                content_type = (headers.get("content-type") or "").lower()
                if path.startswith("/assets/") and status_code == 200:
                    headers["Cache-Control"] = "public, max-age=31536000, immutable"
                elif not path.startswith("/api/") and content_type.startswith("text/html"):
                    headers["Cache-Control"] = "no-cache, must-revalidate"
            await send(message)

        await self.app(scope, receive, send_wrapper)


@asynccontextmanager
async def _app_lifespan(_app: FastAPI):
    """应用生命周期钩子：退出时优雅关闭本地 OCR 异步线程池，防止任务中途截断。"""
    yield
    try:
        queue = get_task_queue()
        if isinstance(queue, LocalThreadQueue):
            queue.shutdown()
    except Exception as exc:
        logger.warning("应用退出关闭本地任务线程池时发生异常: %s", exc)
    mark_current_worker_dead()


def create_app() -> FastAPI:
    """构造并配置 FastAPI 应用实例。"""
    configure_structured_logging()
    settings = get_settings()
    settings.validate_production_security()

    app = FastAPI(
        title=settings.APP_NAME,
        description="基于轻量 OCR（RapidOCR / ONNX Runtime）的试卷识别与错题归集辅助平台后端服务",
        version="1.7.0",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=_app_lifespan,
    )

    # FastAPI 中间件后注册位于最外层；按 内 -> 外 顺序注册确保可观测层包裹全链路
    app.add_middleware(PgTenantContextResetMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(EdgeStaticCacheMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # 最外层全链路观测中间件（注入 X-Request-ID / X-Response-Time-Ms 并统计含外层中间件在内的完整耗时）
    app.add_middleware(ObservabilityMiddleware)

    # 业务异常统一转换
    @app.exception_handler(BusinessException)
    async def business_exception_handler(_request: Request, exc: BusinessException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content={"code": exc.code, "message": exc.message, "data": None},
        )

    # 请求参数校验异常统一转换
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        first_err = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first_err.get("loc", []))
        msg = first_err.get("msg", "请求参数格式错误")
        return JSONResponse(
            status_code=422,
            content={"code": ERR_VALIDATION, "message": f"参数校验失败（{loc}）: {msg}", "data": None},
        )

    # HTTP 异常统一转换
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = ERR_NOT_FOUND if exc.status_code == 404 else ERR_VALIDATION
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": code, "message": str(exc.detail), "data": None},
        )

    # 兜底未知异常，防止泄露内部堆栈给客户端
    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("未捕获的服务端异常: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"code": ERR_INTERNAL, "message": "服务器内部异常，请稍后重试", "data": None},
        )

    app.include_router(api_router)

    # 若已构建前端生产产物（frontend/dist），挂载为同源单端口应用，实现桌面快捷方式秒启与零跨域
    dist_dir = (PROJECT_ROOT / "frontend" / "dist").resolve()
    index_html = dist_dir / "index.html"

    @app.get("/metrics", tags=["可观测监控"], summary="Prometheus 标准抓取端点（兼容浏览器前端监控页直达）")
    async def root_prometheus_metrics(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    ):
        """Prometheus / curl 抓取返回标准 0.0.4 文本（仅限内网或管理员）；浏览器直接刷新 /metrics 返回 SPA 监控大屏。"""
        accept = (request.headers.get("accept") or "").lower()
        if "text/html" in accept and index_html.exists():
            return FileResponse(str(index_html))
        assert_prometheus_scrape_allowed(request, credentials)
        body = metrics_collector.render_prometheus(
            cache_stats=get_cache().stats(),
            rate_limit_blocked=rate_limiter.blocked_total,
        )
        return PlainTextResponse(content=body, media_type=PROMETHEUS_CONTENT_TYPE)

    if index_html.exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend_assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str):
            """为前端单页路由提供兜底响应，严格放行 /api 与 Swagger 路径并防止目录穿越。"""
            if full_path.startswith("api/") or full_path in {"api", "docs", "redoc", "openapi.json", "metrics"}:
                raise StarletteHTTPException(status_code=404, detail="请求的接口路径不存在")
            if full_path:
                candidate = (dist_dir / full_path).resolve()
                if dist_dir in candidate.parents and candidate.is_file():
                    return FileResponse(str(candidate))
            return FileResponse(str(index_html))

    return app


app = create_app()
