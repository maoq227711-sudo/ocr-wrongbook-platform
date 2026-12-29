"""安全认证模块：bcrypt 密码哈希、JWT 令牌签发解析、HMAC 短时效文件签名与角色鉴权。"""

import hashlib
import hmac
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import bcrypt
import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.auth_state import token_revocation_store
from app.core.config import get_settings
from app.core.response import BusinessException, ERR_FORBIDDEN, ERR_UNAUTHORIZED
from app.infra.database import get_db
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)
REFRESH_COOKIE_NAME = "ocr_refresh_token"


def _compute_file_sig(
    category: str,
    filename: str,
    exp: int,
    tenant_id: str | None = None,
    user_id: int | None = None,
) -> str:
    """使用独立文件签名密钥计算 HMAC-SHA256 文件访问签名，并绑定租户与用户归属防止越权传播。"""
    settings = get_settings()
    tid = (tenant_id or "").strip()
    uid = "" if user_id is None else str(int(user_id))
    msg = f"{category}/{filename}:{exp}:{tid}:{uid}".encode("utf-8")
    return hmac.new(settings.resolved_file_sign_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]


def sign_file_url(
    url: str | None,
    expire_seconds: int | None = None,
    tenant_id: str | None = None,
    user_id: int | None = None,
) -> str | None:
    """为 /api/v1/files/{category}/{filename} 附加短时效、独立密钥且绑定租户/用户的 HMAC 签名参数。"""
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
    tid = (tenant_id or "").strip()
    sig = _compute_file_sig(category, filename, exp, tenant_id=tid, user_id=user_id)

    existing_qs = [(k, v) for k, v in parse_qsl(parts.query) if k not in {"exp", "sig", "tid", "uid"}]
    existing_qs.append(("exp", str(exp)))
    if tid:
        existing_qs.append(("tid", tid))
    if user_id is not None:
        existing_qs.append(("uid", str(int(user_id))))
    existing_qs.append(("sig", sig))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(existing_qs), parts.fragment))


def verify_file_signature(
    category: str,
    filename: str,
    exp: int | None,
    sig: str | None,
    tenant_id: str | None = None,
    user_id: int | None = None,
) -> bool:
    """校验文件访问签名是否在有效期内、租户/用户绑定一致且与独立服务端 HMAC 匹配（防时序攻击）。"""
    if exp is None or not sig:
        return False
    if int(time.time()) > exp:
        return False
    expected = _compute_file_sig(category, filename, exp, tenant_id=tenant_id, user_id=user_id)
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


def create_access_token(
    user_id: int,
    username: str,
    role: str,
    tenant_id: str = "default",
) -> str:
    """签发短效 JWT Access Token（含唯一 jti 与 typ=access 声明，支持服务端登出即刻撤销）。"""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=settings.JWT_EXPIRE_MINUTES)
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "tid": tenant_id,
        "typ": "access",
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_refresh_token(
    user_id: int,
    username: str,
    role: str,
    tenant_id: str = "default",
    family_id: str | None = None,
) -> tuple[str, str, str]:
    """签发用于单次轮换的 Refresh Token；返回 (token, jti, family_id)。"""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expire = now + timedelta(days=settings.JWT_REFRESH_EXPIRE_DAYS)
    jti = uuid.uuid4().hex
    fid = family_id or uuid.uuid4().hex
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "tid": tenant_id,
        "typ": "refresh",
        "jti": jti,
        "fid": fid,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, jti, fid


def decode_access_token(token: str) -> dict:
    """解析并校验 JWT Access Token（拒绝 Refresh Token 混用与已登出黑名单令牌）。"""
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise BusinessException("登录凭证已过期，请重新登录", code=ERR_UNAUTHORIZED, http_status=401) from exc
    except jwt.InvalidTokenError as exc:
        raise BusinessException("无效的登录凭证", code=ERR_UNAUTHORIZED, http_status=401) from exc

    tok_type = payload.get("typ")
    if tok_type is not None and tok_type != "access":
        raise BusinessException("无效的访问令牌类型", code=ERR_UNAUTHORIZED, http_status=401)

    jti = str(payload.get("jti") or "")
    if jti and token_revocation_store.is_jti_revoked(jti):
        raise BusinessException("登录凭证已失效，请重新登录", code=ERR_UNAUTHORIZED, http_status=401)
    return payload


def decode_refresh_token(token: str) -> dict:
    """解析并校验 Refresh Token 签名与类型（重放与令牌族吊销由轮换逻辑原子判定）。"""
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise BusinessException("刷新凭证已过期，请重新登录", code=ERR_UNAUTHORIZED, http_status=401) from exc
    except jwt.InvalidTokenError as exc:
        raise BusinessException("无效的刷新凭证", code=ERR_UNAUTHORIZED, http_status=401) from exc

    if payload.get("typ") != "refresh" or not payload.get("jti") or not payload.get("fid"):
        raise BusinessException("刷新凭证格式无效", code=ERR_UNAUTHORIZED, http_status=401)
    return payload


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

    from app.core.tenant import assert_tenant_active, get_user_tenant_id, pg_auth_lookup_context, set_pg_tenant_context

    with pg_auth_lookup_context(db):
        user = db.get(User, int(user_id_str))
    if user is None:
        raise BusinessException("当前用户不存在或已被移除", code=ERR_UNAUTHORIZED, http_status=401)
    if not getattr(user, "is_active", True):
        raise BusinessException("该账号已被管理员禁用，请联系管理员处理", code=ERR_FORBIDDEN, http_status=403)

    tid = get_user_tenant_id(user)
    is_admin = user.role == "admin"
    if not is_admin:
        assert_tenant_active(db, tid, auto_create=False)
    set_pg_tenant_context(db, tid, is_admin=is_admin)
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


def assert_same_tenant_or_admin(owner_tenant_id: str | None, current_user: User) -> None:
    """强制同租户隔离校验：管理员放行，其余角色严格限定在本人所属租户内。"""
    if current_user.role == "admin":
        return
    from app.core.tenant import get_user_tenant_id, normalize_tenant_id

    if not owner_tenant_id or normalize_tenant_id(owner_tenant_id) != get_user_tenant_id(current_user):
        raise BusinessException("禁止跨租户访问其他学校或组织的数据", code=ERR_FORBIDDEN, http_status=403)


def assert_question_read_access(question: object, current_user: User) -> None:
    """统一错题只读访问守卫：管理员全局放行、学生仅本人、教师严格限定同租户。"""
    if current_user.role == "admin":
        return
    owner_id = getattr(question, "user_id", None)
    if owner_id == current_user.id:
        return
    if current_user.role == "teacher":
        owner = getattr(question, "user", None)
        if owner is None:
            raise BusinessException("无法确认错题所属租户，已拒绝跨用户访问", code=ERR_FORBIDDEN, http_status=403)
        from app.core.tenant import get_user_tenant_id

        assert_same_tenant_or_admin(get_user_tenant_id(owner), current_user)
        return
    raise BusinessException("无权访问或修改其他用户的数据", code=ERR_FORBIDDEN, http_status=403)
