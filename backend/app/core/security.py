"""安全认证模块：bcrypt 密码哈希、JWT 令牌签发解析、HMAC 短时效文件签名与角色鉴权。"""

import hashlib
import hmac
import time
from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import bcrypt
import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.response import BusinessException, ERR_FORBIDDEN, ERR_UNAUTHORIZED
from app.infra.database import get_db
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


def _compute_file_sig(category: str, filename: str, exp: int) -> str:
    """使用服务端密钥计算 HMAC-SHA256 文件访问签名，防止未授权读取与路径篡改。"""
    settings = get_settings()
    msg = f"{category}/{filename}:{exp}".encode("utf-8")
    return hmac.new(settings.JWT_SECRET_KEY.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]


def sign_file_url(url: str | None, expire_seconds: int | None = None) -> str | None:
    """为 /api/v1/files/{category}/{filename} 附加短时效 HMAC 签名查询参数。"""
    if not url or not url.startswith("/api/v1/files/"):
        return url
    parts = urlsplit(url)
    path_tail = parts.path[len("/api/v1/files/") :]
    segs = path_tail.split("/")
    if len(segs) != 2:
        return url
    category, filename = segs[0], segs[1]
    ttl = expire_seconds if expire_seconds is not None else get_settings().FILE_URL_SIGN_EXPIRE_SECONDS
    exp = int(time.time()) + max(60, ttl)
    sig = _compute_file_sig(category, filename, exp)

    existing_qs = [(k, v) for k, v in parse_qsl(parts.query) if k not in {"exp", "sig"}]
    existing_qs.extend([("exp", str(exp)), ("sig", sig)])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(existing_qs), parts.fragment))


def verify_file_signature(category: str, filename: str, exp: int | None, sig: str | None) -> bool:
    """校验文件访问签名是否在有效期内且与服务端 HMAC 一致（防时序攻击）。"""
    if exp is None or not sig:
        return False
    if int(time.time()) > exp:
        return False
    expected = _compute_file_sig(category, filename, exp)
    return hmac.compare_digest(expected, sig)


def hash_password(password: str) -> str:
    """使用 bcrypt 生成带随机盐值的密码哈希。"""
    salt = bcrypt.gensalt(rounds=12)
    hashed = bcrypt.hashpw(password.encode("utf-8"), salt)
    return hashed.decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """校验明文密码与 bcrypt 哈希是否匹配。"""
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(user_id: int, username: str, role: str) -> str:
    """签发带过期时间的 JWT Access Token。"""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=settings.JWT_EXPIRE_MINUTES)
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    """解析并校验 JWT Token，失败统一抛出未授权业务异常。"""
    settings = get_settings()
    try:
        return jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise BusinessException("登录凭证已过期，请重新登录", code=ERR_UNAUTHORIZED, http_status=401) from exc
    except jwt.InvalidTokenError as exc:
        raise BusinessException("无效的登录凭证", code=ERR_UNAUTHORIZED, http_status=401) from exc


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """解析请求头中的 Bearer Token 并加载当前登录用户实体。"""
    if credentials is None or not credentials.credentials:
        raise BusinessException("请先登录后再访问此接口", code=ERR_UNAUTHORIZED, http_status=401)

    payload = decode_access_token(credentials.credentials)
    user_id_str = payload.get("sub")
    if not user_id_str or not str(user_id_str).isdigit():
        raise BusinessException("登录凭证缺少用户信息", code=ERR_UNAUTHORIZED, http_status=401)

    user = db.get(User, int(user_id_str))
    if user is None:
        raise BusinessException("当前用户不存在或已被移除", code=ERR_UNAUTHORIZED, http_status=401)
    return user


def require_roles(*allowed_roles: str) -> Callable:
    """生成基于角色的权限校验依赖（RBAC）。"""

    def _checker(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in allowed_roles:
            raise BusinessException("当前账号权限不足，无法执行该操作", code=ERR_FORBIDDEN, http_status=403)
        return current_user

    return _checker


def assert_owner_or_admin(resource_user_id: int, current_user: User) -> None:
    """强制数据隔离校验：学生仅能操作本人数据，管理员可跨用户维护。"""
    if current_user.role == "admin":
        return
    if resource_user_id != current_user.id:
        raise BusinessException("无权访问或修改其他用户的数据", code=ERR_FORBIDDEN, http_status=403)
