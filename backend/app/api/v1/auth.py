"""认证与用户信息路由（/api/v1/auth）：防垂直越权、防爆破锁定、Access+HttpOnly Refresh 轮换与服务端登出黑名单。"""

import hmac
import time

from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_state import ERR_ACCOUNT_LOCKED, login_lockout_guard, token_revocation_store
from app.core.config import get_settings
from app.core.rate_limit import enforce_rate_limit
from app.core.response import BusinessException, ERR_CONFLICT, ERR_FORBIDDEN, ERR_UNAUTHORIZED, ok
from app.core.security import (
    REFRESH_COOKIE_NAME,
    bearer_scheme,
    create_access_token,
    create_refresh_token,
    decode_access_token,
    decode_refresh_token,
    get_current_user,
    hash_password,
    verify_password,
)
from app.core.tenant import assert_tenant_active, ensure_tenant_exists, get_user_tenant_id, normalize_tenant_id
from app.infra.database import get_db
from app.models.user import User
from app.schemas.auth import LoginData, LoginRequest, RefreshRequest, RegisterRequest, UserOut

router = APIRouter(prefix="/auth", tags=["认证鉴权"])

_REFRESH_COOKIE_PATH = "/api/v1/auth"


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    """将 Refresh Token 写入 HttpOnly + SameSite=Lax Cookie，降低前端 XSS 窃取长效凭证风险。"""
    settings = get_settings()
    max_age = max(3600, int(settings.JWT_REFRESH_EXPIRE_DAYS) * 86400)
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        samesite="lax",
        secure=settings.is_production_mode,
        path=_REFRESH_COOKIE_PATH,
        max_age=max_age,
    )


def _clear_refresh_cookie(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=_REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=settings.is_production_mode,
    )


@router.post("/register", summary="用户注册（教师角色需校验邀请码）")
def register(payload: RegisterRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    """注册新用户；公开注册默认仅开放 student，注册 teacher 必须校验服务端教师邀请码。"""
    enforce_rate_limit(request, "auth_register", limit=30, window_seconds=60)
    username = payload.username.strip()

    if payload.role == "teacher":
        expected_code = get_settings().TEACHER_INVITE_CODE
        supplied = (payload.invite_code or "").strip()
        if not expected_code or not hmac.compare_digest(supplied, expected_code):
            raise BusinessException(
                "教师账号注册需要有效的教师邀请码，请联系管理员获取",
                code=ERR_FORBIDDEN,
                http_status=403,
            )

    existing = db.scalar(select(User).where(User.username == username))
    if existing is not None:
        raise BusinessException("该用户名已被占用，请更换后重试", code=ERR_CONFLICT, http_status=409)

    tid = normalize_tenant_id(payload.tenant_id, strict=True)
    assert_tenant_active(db, tid, auto_create=False)
    ensure_tenant_exists(db, tid)

    user = User(
        username=username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name.strip() or username,
        role=payload.role,
        tenant_id=tid,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException("该用户名已被占用，请更换后重试", code=ERR_CONFLICT, http_status=409) from exc
    db.refresh(user)
    return ok(UserOut.model_validate(user).model_dump(mode="json"), message="注册成功")


@router.post("/login", summary="用户登录（防爆破锁定 + Access/Refresh 双令牌签发）")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    """校验用户名密码并签发短效 Access Token 与 HttpOnly Refresh Token Cookie。"""
    enforce_rate_limit(request, "auth_login", limit=60, window_seconds=60)
    settings = get_settings()
    username = payload.username.strip()

    locked_seconds = login_lockout_guard.check_locked(username)
    if locked_seconds > 0:
        raise BusinessException(
            f"密码连续错误次数过多，账号已临时锁定，请 {locked_seconds} 秒后再试",
            code=ERR_ACCOUNT_LOCKED,
            http_status=429,
        )

    user = db.scalar(select(User).where(User.username == username))
    if user is None or not verify_password(payload.password, user.password_hash):
        attempts, new_lock = login_lockout_guard.record_failure(
            username,
            max_attempts=settings.LOGIN_MAX_ATTEMPTS,
            lockout_seconds=settings.LOGIN_LOCKOUT_SECONDS,
        )
        if new_lock > 0:
            raise BusinessException(
                f"连续 {attempts} 次密码错误，账号已临时锁定 {new_lock} 秒",
                code=ERR_ACCOUNT_LOCKED,
                http_status=429,
            )
        raise BusinessException("用户名或密码错误", code=ERR_UNAUTHORIZED, http_status=401)

    login_lockout_guard.clear_failures(username)
    tid = get_user_tenant_id(user)
    if user.role != "admin":
        assert_tenant_active(db, tid, auto_create=False)
    access_token = create_access_token(user_id=user.id, username=user.username, role=user.role, tenant_id=tid)
    refresh_token, _rt_jti, _fid = create_refresh_token(
        user_id=user.id,
        username=user.username,
        role=user.role,
        tenant_id=tid,
    )
    _set_refresh_cookie(response, refresh_token)

    data = LoginData(
        access_token=access_token,
        expires_in=int(settings.JWT_EXPIRE_MINUTES) * 60,
        user=UserOut.model_validate(user),
    )
    return ok(data.model_dump(mode="json"), message="登录成功")


@router.post("/refresh", summary="Refresh Token 单次轮换续期")
def refresh_access_token(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = Body(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """校验 HttpOnly Refresh Cookie（或可选 body），执行单次轮换；检测重放立即吊销整个令牌族。"""
    enforce_rate_limit(request, "auth_refresh", limit=60, window_seconds=60)
    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME) or (payload.refresh_token if payload else None)
    if not raw_refresh:
        _clear_refresh_cookie(response)
        raise BusinessException("缺少刷新凭证，请重新登录", code=ERR_UNAUTHORIZED, http_status=401)

    claims = decode_refresh_token(raw_refresh)
    jti = str(claims.get("jti") or "")
    fid = str(claims.get("fid") or "")
    exp_ts = int(claims.get("exp") or 0)
    remaining_ttl = max(60, exp_ts - int(time.time()))

    # 令牌族已被吊销或当前 Refresh 已被拉黑 -> 拒绝续期
    if token_revocation_store.is_family_revoked(fid) or token_revocation_store.is_jti_revoked(jti):
        _clear_refresh_cookie(response)
        raise BusinessException("刷新凭证已失效，请重新登录", code=ERR_UNAUTHORIZED, http_status=401)

    # 先校验用户存在性与租户启用状态，再原子消费 Refresh JTI（避免停用租户误消费引发重放告警）
    sub = claims.get("sub")
    if not sub or not str(sub).isdigit():
        _clear_refresh_cookie(response)
        raise BusinessException("刷新凭证用户信息无效", code=ERR_UNAUTHORIZED, http_status=401)

    user = db.get(User, int(sub))
    if user is None:
        _clear_refresh_cookie(response)
        raise BusinessException("当前用户不存在或已被移除", code=ERR_UNAUTHORIZED, http_status=401)

    settings = get_settings()
    tid = get_user_tenant_id(user)
    if user.role != "admin":
        try:
            assert_tenant_active(db, tid, auto_create=False)
        except BusinessException:
            _clear_refresh_cookie(response)
            raise

    # 原子单次消费校验：若该 Refresh Token 已被轮换过，判定为重放攻击，立即按完整周期吊销整条令牌族
    family_revoke_ttl = max(remaining_ttl, int(settings.JWT_REFRESH_EXPIRE_DAYS) * 86400)
    if not token_revocation_store.consume_refresh_jti(jti, ttl_seconds=remaining_ttl):
        token_revocation_store.revoke_family(fid, ttl_seconds=family_revoke_ttl)
        _clear_refresh_cookie(response)
        raise BusinessException("检测到刷新凭证异常重放，已安全吊销会话，请重新登录", code=ERR_UNAUTHORIZED, http_status=401)

    new_access = create_access_token(user_id=user.id, username=user.username, role=user.role, tenant_id=tid)
    new_refresh, _new_jti, _ = create_refresh_token(
        user_id=user.id,
        username=user.username,
        role=user.role,
        tenant_id=tid,
        family_id=fid,
    )
    _set_refresh_cookie(response, new_refresh)

    data = LoginData(
        access_token=new_access,
        expires_in=int(settings.JWT_EXPIRE_MINUTES) * 60,
        user=UserOut.model_validate(user),
    )
    return ok(data.model_dump(mode="json"), message="会话已续期")


@router.post("/logout", summary="服务端安全登出（即刻拉黑当前 Access 与 Refresh 令牌）")
def logout(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = Body(default=None),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict:
    """将当前 Access Token JTI 与 Refresh 令牌族写入服务端撤销黑名单并清除 HttpOnly Cookie。"""
    enforce_rate_limit(request, "auth_logout", limit=60, window_seconds=60)
    now_ts = int(time.time())

    if credentials and credentials.credentials:
        try:
            acc_claims = decode_access_token(credentials.credentials)
            acc_jti = str(acc_claims.get("jti") or "")
            acc_ttl = max(60, int(acc_claims.get("exp") or now_ts) - now_ts)
            if acc_jti:
                token_revocation_store.revoke_jti(acc_jti, ttl_seconds=acc_ttl)
        except BusinessException:
            # 令牌已过期或无效时仍允许幂等完成登出清理
            pass

    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME) or (payload.refresh_token if payload else None)
    if raw_refresh:
        try:
            rt_claims = decode_refresh_token(raw_refresh)
            rt_jti = str(rt_claims.get("jti") or "")
            rt_fid = str(rt_claims.get("fid") or "")
            rt_ttl = max(60, int(rt_claims.get("exp") or now_ts) - now_ts)
            family_revoke_ttl = max(rt_ttl, int(get_settings().JWT_REFRESH_EXPIRE_DAYS) * 86400)
            if rt_jti:
                token_revocation_store.revoke_jti(rt_jti, ttl_seconds=rt_ttl)
            if rt_fid:
                token_revocation_store.revoke_family(rt_fid, ttl_seconds=family_revoke_ttl)
        except BusinessException:
            pass

    _clear_refresh_cookie(response)
    return ok({"logged_out": True}, message="已安全退出登录")


@router.get("/me", summary="获取当前登录用户信息")
def get_me(current_user: User = Depends(get_current_user)) -> dict:
    """基于 Bearer Token 返回当前账号信息与角色。"""
    return ok(UserOut.model_validate(current_user).model_dump(mode="json"))
