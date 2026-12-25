"""全局应用配置管理，支持本地轻量模式（local）与容器生产模式（docker）无缝切换。"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

# 项目根目录与后端根目录（自动定位，避免因工作目录不同导致路径漂移）
BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    """应用全局配置项，优先读取环境变量与项目根目录 .env 文件。"""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 运行模式与基础信息
    APP_MODE: Literal["local", "docker"] = "local"
    APP_NAME: str = "轻量OCR试卷识别与错题归集平台"
    APP_ENV: str = "development"
    DEBUG: bool = True

    # JWT 与文件签名安全配置
    JWT_SECRET_KEY: str = "ocr-wrongbook-dev-secret-key-please-override-in-prod-2026"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 1440
    FILE_URL_SIGN_EXPIRE_SECONDS: int = 7200
    TEACHER_INVITE_CODE: str = "TEACHER-2026"

    # 数据库配置（默认指向根目录 data/app.db）
    DATABASE_URL: str = ""

    # 对象存储配置（local | minio）
    STORAGE_BACKEND: Literal["local", "minio"] = "local"
    LOCAL_STORAGE_DIR: str = ""
    MINIO_ENDPOINT: str = "minio:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"
    MINIO_BUCKET: str = "ocr-wrongbook"
    MINIO_SECURE: bool = False

    # 异步任务队列与高并发缓存/限流配置（local | celery / redis）
    QUEUE_BACKEND: Literal["local", "celery"] = "local"
    LOCAL_QUEUE_WORKERS: int = 2
    OCR_MAX_QUEUE_DEPTH: int = 50
    CELERY_BROKER_URL: str = "redis://redis:6379/0"
    CELERY_RESULT_BACKEND: str = "redis://redis:6379/1"
    CACHE_BACKEND: Literal["local", "redis"] = "local"
    CACHE_REDIS_URL: str = "redis://redis:6379/2"
    CACHE_MAX_ENTRIES: int = 2048
    RATE_LIMIT_ENABLED: bool = True

    # 轻量 OCR 引擎参数
    OCR_INTRA_OP_THREADS: int = 4
    OCR_LOW_CONFIDENCE_THRESHOLD: float = 0.80
    ENABLE_FORMULA_OCR: bool = False

    # 可选 AI 错题解析助手（OpenAI 兼容接口，默认关闭以保障100%离线运行）
    ENABLE_LLM_HELPER: bool = False
    LLM_API_BASE: str = "https://api.openai.com/v1"
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "gpt-4o-mini"

    # 文件上传限制与跨域白名单
    MAX_UPLOAD_MB: int = 20
    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost,http://127.0.0.1"

    @property
    def resolved_database_url(self) -> str:
        """解析最终数据库连接串；若未显式指定则默认指向项目根目录 data/app.db。"""
        if self.DATABASE_URL:
            # 处理相对路径的 SQLite 连接串，统一基于 backend 目录解析为绝对路径
            if self.DATABASE_URL.startswith("sqlite:///") and not self.DATABASE_URL.startswith("sqlite:////"):
                rel = self.DATABASE_URL[len("sqlite:///") :]
                if rel != ":memory:" and not Path(rel).is_absolute():
                    abs_path = (BACKEND_DIR / rel).resolve()
                    abs_path.parent.mkdir(parents=True, exist_ok=True)
                    return f"sqlite:///{abs_path.as_posix()}"
            return self.DATABASE_URL

        default_db = (PROJECT_ROOT / "data" / "app.db").resolve()
        default_db.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{default_db.as_posix()}"

    @property
    def resolved_storage_dir(self) -> Path:
        """解析本地对象存储目录，并确保目录已自动创建。"""
        if self.LOCAL_STORAGE_DIR:
            p = Path(self.LOCAL_STORAGE_DIR)
            target = p if p.is_absolute() else (BACKEND_DIR / p).resolve()
        else:
            target = (PROJECT_ROOT / "data" / "storage").resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target

    @property
    def cors_origin_list(self) -> list[str]:
        """将逗号分隔的跨域白名单转换为列表。"""
        return [item.strip() for item in self.CORS_ORIGINS.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    """获取缓存的全局配置单例。"""
    return Settings()
