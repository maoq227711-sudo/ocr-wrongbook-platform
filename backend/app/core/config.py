"""全局应用配置管理，支持本地轻量模式（local）与容器生产模式（docker）无缝切换。"""

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

# 项目根目录与后端根目录（自动定位，避免因工作目录不同导致路径漂移）
BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent

_DEFAULT_WEAK_JWT_SECRETS = {
    "",
    "ocr-wrongbook-dev-secret-key-please-override-in-prod-2026",
    "please-change-jwt-secret-in-prod-2026",
    "please-change-file-sign-secret-in-prod-2026",
    "changeme",
    "secret",
}
_DEFAULT_WEAK_INVITE_CODES = {"", "TEACHER-2026", "123456", "admin"}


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

    # JWT 与文件签名安全配置（生产环境必须独立注入强密钥）
    JWT_SECRET_KEY: str = "ocr-wrongbook-dev-secret-key-please-override-in-prod-2026"
    FILE_SIGN_SECRET_KEY: str = ""
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 30
    JWT_REFRESH_EXPIRE_DAYS: int = 7
    FILE_URL_SIGN_EXPIRE_SECONDS: int = 1800
    TEACHER_INVITE_CODE: str = "TEACHER-2026"
    LOGIN_MAX_ATTEMPTS: int = 5
    LOGIN_LOCKOUT_SECONDS: int = 900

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
    RATE_LIMIT_BACKEND: Literal["auto", "local", "redis"] = "auto"
    RATE_LIMIT_MAX_BUCKETS: int = 10000
    TRUSTED_PROXY_IPS: str = "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

    # 轻量 OCR 引擎参数
    OCR_INTRA_OP_THREADS: int = 4
    OCR_LOW_CONFIDENCE_THRESHOLD: float = 0.80
    ENABLE_FORMULA_OCR: bool = False

    # 可选 AI 错题解析助手（OpenAI 兼容接口，默认关闭以保障100%离线运行）
    ENABLE_LLM_HELPER: bool = False
    LLM_API_BASE: str = "https://api.openai.com/v1"
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "gpt-4o-mini"

    # 可插拔向量检索后端（tfidf 本地默认 | pgvector 持久化向量索引 | openai_embedding 可选在线稠密语义向量）
    RETRIEVER_BACKEND: Literal["tfidf", "openai_embedding", "pgvector"] = "tfidf"
    EMBEDDING_PROVIDER: Literal["auto", "openai", "onnx", "hash"] = "auto"
    EMBEDDING_API_BASE: str = ""
    EMBEDDING_API_KEY: str = ""
    EMBEDDING_MODEL: str = "text-embedding-3-small"
    LOCAL_EMBEDDING_ONNX_DIR: str = ""
    LOCAL_EMBEDDING_MODEL_NAME: str = "bge-small-zh-v1.5"

    # 可选企业级 OIDC / SSO 单点登录配置（默认关闭，按需启用）
    OIDC_ENABLED: bool = False
    OIDC_PROVIDER_NAME: str = "校园统一身份认证（SSO）"
    OIDC_CLIENT_ID: str = ""
    OIDC_CLIENT_SECRET: str = ""
    OIDC_AUTHORIZE_URL: str = ""
    OIDC_TOKEN_URL: str = ""
    OIDC_USERINFO_URL: str = ""
    OIDC_REDIRECT_URI: str = "http://localhost:5173/login"
    OIDC_SCOPES: str = "openid profile email"
    OIDC_DEFAULT_TENANT_ID: str = "default"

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

        base_dir = BACKEND_DIR if PROJECT_ROOT == Path("/") else PROJECT_ROOT
        default_db = (base_dir / "data" / "app.db").resolve()
        default_db.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{default_db.as_posix()}"

    @property
    def resolved_storage_dir(self) -> Path:
        """解析本地对象存储目录，并确保目录已自动创建。"""
        if self.LOCAL_STORAGE_DIR:
            p = Path(self.LOCAL_STORAGE_DIR)
            target = p if p.is_absolute() else (BACKEND_DIR / p).resolve()
        else:
            base_dir = BACKEND_DIR if PROJECT_ROOT == Path("/") else PROJECT_ROOT
            target = (base_dir / "data" / "storage").resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target

    @property
    def resolved_file_sign_secret(self) -> str:
        """解析独立文件签名密钥：未显式配置时使用域隔离派生密钥，避免与 JWT 签名密钥直接复用。"""
        raw = (self.FILE_SIGN_SECRET_KEY or "").strip()
        if raw:
            return raw
        return hashlib.sha256(f"ocrwb-file-sign-domain-v1:{self.JWT_SECRET_KEY}".encode("utf-8")).hexdigest()

    @property
    def is_production_mode(self) -> bool:
        """判断是否处于生产/容器部署模式。"""
        return self.APP_MODE == "docker" or self.APP_ENV.strip().lower() in {"production", "prod"}

    def validate_production_security(self) -> None:
        """生产模式启动安全基线校验（Fail-Fast）：拦截默认弱密钥、密钥复用与默认教师邀请码。"""
        if not self.is_production_mode:
            return
        errors: list[str] = []
        jwt_key = (self.JWT_SECRET_KEY or "").strip()
        file_key = (self.FILE_SIGN_SECRET_KEY or "").strip()
        invite = (self.TEACHER_INVITE_CODE or "").strip()

        if jwt_key in _DEFAULT_WEAK_JWT_SECRETS or len(jwt_key) < 32:
            errors.append("JWT_SECRET_KEY 必须为非默认强随机密钥且长度不少于 32 字符")
        if not file_key or file_key in _DEFAULT_WEAK_JWT_SECRETS or len(file_key) < 32:
            errors.append("FILE_SIGN_SECRET_KEY 在生产模式必须显式配置且长度不少于 32 字符")
        elif file_key == jwt_key:
            errors.append("FILE_SIGN_SECRET_KEY 不得与 JWT_SECRET_KEY 复用同一密钥")
        if invite in _DEFAULT_WEAK_INVITE_CODES or len(invite) < 8:
            errors.append("TEACHER_INVITE_CODE 在生产模式必须覆盖默认值且长度不少于 8 字符")

        if errors:
            raise RuntimeError("生产安全校验失败（拒绝带弱配置启动）：" + "；".join(errors))

    @property
    def cors_origin_list(self) -> list[str]:
        """将逗号分隔的跨域白名单转换为列表。"""
        return [item.strip() for item in self.CORS_ORIGINS.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    """获取缓存的全局配置单例。"""
    return Settings()
