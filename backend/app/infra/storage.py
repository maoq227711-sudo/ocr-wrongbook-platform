"""统一对象存储抽象层：支持本地目录存储（local）与 MinIO/S3（docker）无缝切换。"""

import io
import re
import uuid
from abc import ABC, abstractmethod
from functools import lru_cache
from pathlib import Path

from app.core.config import get_settings
from app.core.response import BusinessException, ERR_NOT_FOUND, ERR_VALIDATION

ALLOWED_CATEGORIES = {"papers", "crops", "preprocessed", "exports"}
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def sanitize_category(category: str) -> str:
    """校验对象存储分类目录，防止路径穿越攻击。"""
    if category not in ALLOWED_CATEGORIES:
        raise BusinessException(f"非法的文件存储分类: {category}", code=ERR_VALIDATION, http_status=400)
    return category


def sanitize_filename(filename: str) -> str:
    """校验文件名仅包含安全字符，杜绝目录穿越（.. 或路径分隔符）。"""
    if not filename or "/" in filename or "\\" in filename or ".." in filename or not SAFE_FILENAME_RE.match(filename):
        raise BusinessException("非法的文件名参数", code=ERR_VALIDATION, http_status=400)
    return filename


def generate_storage_name(ext: str) -> str:
    """生成全局唯一的随机存储文件名。"""
    clean_ext = ext.lower().lstrip(".")
    if not clean_ext or not clean_ext.isalnum():
        clean_ext = "bin"
    return f"{uuid.uuid4().hex}.{clean_ext}"


class StorageBackend(ABC):
    """对象存储统一接口定义。"""

    @abstractmethod
    def save_bytes(self, category: str, data: bytes, ext: str, filename: str | None = None) -> tuple[str, str]:
        """保存二进制数据，返回 (存储文件名, 相对访问 URL)。"""

    @abstractmethod
    def read_bytes(self, category: str, filename: str) -> bytes:
        """读取已保存的文件字节内容。"""

    @abstractmethod
    def delete(self, category: str, filename: str) -> None:
        """删除指定对象（不存在时静默忽略）。"""

    @abstractmethod
    def resolve_local_path(self, category: str, filename: str) -> Path | None:
        """若底层为本地存储，返回对应绝对路径，便于高效流式响应。"""

    @staticmethod
    def build_api_url(category: str, filename: str) -> str:
        """构造统一的文件访问 API 路径。"""
        return f"/api/v1/files/{category}/{filename}"

    @staticmethod
    def parse_api_url(url: str | None) -> tuple[str, str] | None:
        """从 /api/v1/files/{category}/{filename} 反解析分类与文件名。"""
        if not url:
            return None
        prefix = "/api/v1/files/"
        if not url.startswith(prefix):
            return None
        parts = url[len(prefix) :].split("/")
        if len(parts) != 2:
            return None
        return parts[0], parts[1]


class LocalStorageBackend(StorageBackend):
    """本地磁盘目录存储实现（零内存开销，适配 8GB 内存与断网答辩环境）。"""

    def __init__(self, base_dir: Path):
        self.base_dir = base_dir.resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        for cat in ALLOWED_CATEGORIES:
            (self.base_dir / cat).mkdir(parents=True, exist_ok=True)

    def _safe_path(self, category: str, filename: str) -> Path:
        cat = sanitize_category(category)
        name = sanitize_filename(filename)
        target = (self.base_dir / cat / name).resolve()
        expected_root = (self.base_dir / cat).resolve()
        if expected_root not in target.parents:
            raise BusinessException("检测到非法路径访问", code=ERR_VALIDATION, http_status=400)
        return target

    def save_bytes(self, category: str, data: bytes, ext: str, filename: str | None = None) -> tuple[str, str]:
        cat = sanitize_category(category)
        name = sanitize_filename(filename) if filename else generate_storage_name(ext)
        path = self._safe_path(cat, name)
        path.write_bytes(data)
        return name, self.build_api_url(cat, name)

    def read_bytes(self, category: str, filename: str) -> bytes:
        path = self._safe_path(category, filename)
        if not path.exists():
            raise BusinessException("请求的文件不存在", code=ERR_NOT_FOUND, http_status=404)
        return path.read_bytes()

    def delete(self, category: str, filename: str) -> None:
        path = self._safe_path(category, filename)
        if path.exists():
            path.unlink(missing_ok=True)

    def resolve_local_path(self, category: str, filename: str) -> Path | None:
        path = self._safe_path(category, filename)
        return path if path.exists() else None


class MinIOStorageBackend(StorageBackend):
    """MinIO / S3 对象存储实现（用于 Docker 容器化生产模式）。"""

    def __init__(self, endpoint: str, access_key: str, secret_key: str, bucket: str, secure: bool = False):
        from minio import Minio

        self.bucket = bucket
        self.client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure)
        if not self.client.bucket_exists(bucket):
            self.client.make_bucket(bucket)

    def save_bytes(self, category: str, data: bytes, ext: str, filename: str | None = None) -> tuple[str, str]:
        cat = sanitize_category(category)
        name = sanitize_filename(filename) if filename else generate_storage_name(ext)
        object_name = f"{cat}/{name}"
        self.client.put_object(
            self.bucket,
            object_name,
            io.BytesIO(data),
            length=len(data),
        )
        return name, self.build_api_url(cat, name)

    def read_bytes(self, category: str, filename: str) -> bytes:
        cat = sanitize_category(category)
        name = sanitize_filename(filename)
        object_name = f"{cat}/{name}"
        response = None
        try:
            response = self.client.get_object(self.bucket, object_name)
            return response.read()
        except Exception as exc:
            # 仅对明确的对象/桶不存在转 404，保留网络超时、断连与 5xx 异常供异步 Worker 自动重试
            err_code = str(getattr(exc, "code", "") or "")
            if err_code in {"NoSuchKey", "NoSuchBucket", "NoSuchObject"}:
                raise BusinessException("请求的对象文件不存在", code=ERR_NOT_FOUND, http_status=404) from exc
            raise
        finally:
            if response is not None:
                response.close()
                response.release_conn()

    def delete(self, category: str, filename: str) -> None:
        cat = sanitize_category(category)
        name = sanitize_filename(filename)
        try:
            self.client.remove_object(self.bucket, f"{cat}/{name}")
        except Exception:
            pass

    def resolve_local_path(self, category: str, filename: str) -> Path | None:
        return None


@lru_cache
def get_storage() -> StorageBackend:
    """根据环境变量配置返回对象存储后端单例。"""
    settings = get_settings()
    if settings.STORAGE_BACKEND == "minio":
        return MinIOStorageBackend(
            endpoint=settings.MINIO_ENDPOINT,
            access_key=settings.MINIO_ACCESS_KEY,
            secret_key=settings.MINIO_SECRET_KEY,
            bucket=settings.MINIO_BUCKET,
            secure=settings.MINIO_SECURE,
        )
    return LocalStorageBackend(settings.resolved_storage_dir)
