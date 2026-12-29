"""认证与用户信息路由（/api/v1/auth）：防垂直越权、防爆破锁定、Access+HttpOnly Refresh 轮换与服务端登出黑名单。"""

import hashlib
import hmac
import secrets
import time
from datetime import timedelta

from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_state import ERR_ACCOUNT_LOCKED, login_lockout_guard, token_revocation_store
from app.core.config import get_settings
from app.core.rate_limit import enforce_rate_limit
from app.core.response import BusinessException, ERR_CONFLICT, ERR_FORBIDDEN, ERR_UNAUTHORIZED, ERR_VALIDATION, ok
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
from app.core.tenant import (
    assert_tenant_active,
    ensure_tenant_exists,
    get_user_tenant_id,
    normalize_tenant_id,
    pg_auth_lookup_context,
    pg_scoped_tenant_tx_context,
)
from app.core.time_utils import utcnow_naive
from app.infra.database import get_db
from app.models.password_reset import PasswordResetToken
from app.models.tenant import Tenant
from app.models.user import User
from app.schemas.auth import (
    LoginData,
    LoginRequest,
    OidcCallbackRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RefreshRequest,
    RegisterRequest,
    UserOut,
)
from app.services.audit_service import record_audit_log
from app.services.oidc_service import (
    build_oidc_authorize_payload,
    exchange_oidc_code_for_userinfo,
    get_oidc_public_config,
    oidc_state_store,
)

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


@router.post("/register", summary="用户注册（禁止私建租户，教师角色校验租户级邀请码）")
def register(payload: RegisterRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    """注册新用户；公开注册仅允许加入已存在且开放注册的租户，注册 teacher 须匹配所属租户邀请码。"""
    enforce_rate_limit(request, "auth_register", limit=30, window_seconds=60)
    username = payload.username.strip()

    tid = normalize_tenant_id(payload.tenant_id, strict=True)
    tenant = db.get(Tenant, tid)
    if tenant is None:
        # 仅 default 租户在全新初始化库时兜底存在；其他租户严禁通过公开注册凭空创建
        if tid == "default":
            tenant = ensure_tenant_exists(db, "default")
        else:
            raise BusinessException(
                f"目标租户（{tid}）不存在或未开放公开注册，请联系平台管理员创建",
                code=ERR_FORBIDDEN,
                http_status=403,
            )

    if not tenant.is_active:
        raise BusinessException(
            f"所属租户（{tid}）已被停用，请联系管理员恢复权限",
            code=ERR_FORBIDDEN,
            http_status=403,
        )
    if not getattr(tenant, "allow_public_register", True):
        raise BusinessException(
            f"所属租户（{tid}）未开放公开自助注册，请联系本租户管理员添加账号",
            code=ERR_FORBIDDEN,
            http_status=403,
        )

    if payload.role == "teacher":
        # 教师邀请码按租户隔离：优先校验租户专属邀请码；仅 default 租户未单独配置时回退全局口令
        tenant_code = (getattr(tenant, "teacher_invite_code", None) or "").strip()
        if tenant_code:
            expected_code = tenant_code
        elif tid == "default":
            expected_code = (get_settings().TEACHER_INVITE_CODE or "").strip()
        else:
            expected_code = ""
        supplied = (payload.invite_code or "").strip()
        if not expected_code or not hmac.compare_digest(supplied, expected_code):
            raise BusinessException(
                "教师账号注册需要所属租户的有效教师邀请码，请联系管理员获取",
                code=ERR_FORBIDDEN,
                http_status=403,
            )

    with pg_scoped_tenant_tx_context(db, tid, allow_auth_lookup=True):
        existing = db.scalar(select(User).where(User.username == username))
        if existing is not None:
            raise BusinessException("该用户名已被占用，请更换后重试", code=ERR_CONFLICT, http_status=409)

        user = User(
            username=username,
            password_hash=hash_password(payload.password),
            display_name=payload.display_name.strip() or username,
            role=payload.role,
            tenant_id=tid,
        )
        db.add(user)
        try:
            db.flush()
            user_out = UserOut.model_validate(user).model_dump(mode="json")
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise BusinessException("该用户名已被占用，请更换后重试", code=ERR_CONFLICT, http_status=409) from exc
    return ok(user_out, message="注册成功")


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

    with pg_auth_lookup_context(db):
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
    if not getattr(user, "is_active", True):
        raise BusinessException("该账号已被管理员禁用，请联系管理员恢复权限", code=ERR_FORBIDDEN, http_status=403)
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

    with pg_auth_lookup_context(db):
        user = db.get(User, int(sub))
    if user is None:
        _clear_refresh_cookie(response)
        raise BusinessException("当前用户不存在或已被移除", code=ERR_UNAUTHORIZED, http_status=401)
    if not getattr(user, "is_active", True):
        _clear_refresh_cookie(response)
        raise BusinessException("该账号已被管理员禁用，请联系管理员恢复权限", code=ERR_FORBIDDEN, http_status=403)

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


@router.post("/password-reset/request", summary="发起密码找回（防账号枚举，签发 15 分钟一次性重置令牌）")
def request_password_reset(
    payload: PasswordResetRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """生成高熵一次性重置令牌（仅存 SHA-256 哈希）；无论账号是否存在均返回一致 200 响应防枚举。"""
    enforce_rate_limit(request, "auth_pwd_reset_req", limit=20, window_seconds=60)
    settings = get_settings()
    username = payload.username.strip()

    with pg_auth_lookup_context(db):
        user = db.scalar(select(User).where(User.username == username))

    dev_token: str | None = None
    if user is not None and getattr(user, "is_active", True):
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        now = utcnow_naive()
        user_tid = get_user_tenant_id(user)
        with pg_scoped_tenant_tx_context(db, user_tid, allow_auth_lookup=True):
            rec = PasswordResetToken(
                user_id=user.id,
                token_hash=token_hash,
                expires_at=now + timedelta(minutes=15),
            )
            db.add(rec)
            record_audit_log(
                db,
                actor=user,
                action="auth.password_reset_request",
                resource_type="user",
                resource_id=user.id,
                tenant_id=user_tid,
                detail={"expires_minutes": 15},
                request=request,
            )
            db.commit()
        if not settings.is_production_mode:
            dev_token = raw_token

    resp_data: dict[str, object] = {"accepted": True, "expires_in_seconds": 900}
    if dev_token is not None:
        resp_data["dev_reset_token"] = dev_token
    return ok(resp_data, message="若账号存在且处于启用状态，已生成一次性密码重置凭证")


@router.post("/password-reset/confirm", summary="确认一次性令牌并重置登录密码")
def confirm_password_reset(
    payload: PasswordResetConfirmRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """原子单次消费 SHA-256 重置令牌（防并发重放 TOCTOU），更新密码并清除登录爆破锁定。"""
    enforce_rate_limit(request, "auth_pwd_reset_confirm", limit=20, window_seconds=60)
    token_hash = hashlib.sha256(payload.token.strip().encode("utf-8")).hexdigest()
    now = utcnow_naive()

    with pg_auth_lookup_context(db):
        rec = db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash))
        if rec is None or rec.used_at is not None or rec.expires_at < now:
            raise BusinessException("重置凭证无效、已使用或已过期，请重新申请", code=ERR_VALIDATION, http_status=400)
        user = db.get(User, rec.user_id)
    if user is None or not getattr(user, "is_active", True):
        raise BusinessException("对应账号不存在或已被禁用", code=ERR_FORBIDDEN, http_status=403)

    user_tid = get_user_tenant_id(user)
    with pg_scoped_tenant_tx_context(db, user_tid, allow_auth_lookup=True):
        # 原子条件消费：并发提交同一令牌仅允许首次成功，彻底杜绝 TOCTOU 重放
        res = db.execute(
            update(PasswordResetToken)
            .where(
                PasswordResetToken.token_hash == token_hash,
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.expires_at >= now,
            )
            .values(used_at=now)
        )
        if res.rowcount != 1:
            db.rollback()
            raise BusinessException("重置凭证无效、已使用或已过期，请重新申请", code=ERR_VALIDATION, http_status=400)

        user.password_hash = hash_password(payload.new_password)
        login_lockout_guard.clear_failures(user.username)
        record_audit_log(
            db,
            actor=user,
            action="auth.password_reset_confirm",
            resource_type="user",
            resource_id=user.id,
            tenant_id=user_tid,
            detail={"method": "reset_token"},
            request=request,
        )
        db.commit()
    return ok({"reset": True}, message="密码已成功重置，请使用新密码登录")


@router.get("/oidc/config", summary="查询 OIDC / SSO 单点登录是否已启用")
def oidc_config() -> dict:
    """向前端暴露当前环境 OIDC/SSO 启用状态与身份源名称。"""
    return ok(get_oidc_public_config())


@router.get("/oidc/authorize", summary="生成带 PKCE 与一次性 state 的 OIDC 授权跳转链接")
def oidc_authorize(request: Request) -> dict:
    """签发防 CSRF state 与 PKCE S256 挑战并返回 IdP 授权地址。"""
    enforce_rate_limit(request, "auth_oidc_authorize", limit=40, window_seconds=60)
    try:
        payload = build_oidc_authorize_payload()
    except ValueError as exc:
        raise BusinessException(str(exc), code=ERR_VALIDATION, http_status=400) from exc
    return ok(payload)


@router.post("/oidc/callback", summary="处理 OIDC/SSO 回调并签发平台 Access + HttpOnly Refresh 会话")
def oidc_callback(
    payload: OidcCallbackRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    """校验一次性 state、完成 PKCE 换票拉取 UserInfo，自动匹配/创建启用租户账号并签发本平台双令牌。"""
    enforce_rate_limit(request, "auth_oidc_callback", limit=40, window_seconds=60)
    if not get_oidc_public_config()["enabled"]:
        raise BusinessException("当前未启用 OIDC/SSO 单点登录", code=ERR_VALIDATION, http_status=400)

    verifier = oidc_state_store.consume(payload.state)
    if not verifier:
        raise BusinessException("OIDC state 无效、已过期或已使用，请重新发起单点登录", code=ERR_VALIDATION, http_status=400)

    try:
        claims = exchange_oidc_code_for_userinfo(payload.code, verifier)
    except Exception as exc:
        raise BusinessException(f"OIDC 身份认证交换失败：{exc}", code=ERR_UNAUTHORIZED, http_status=401) from exc

    settings = get_settings()
    oidc_sub = str(claims.get("sub") or "").strip()[:128]
    if not oidc_sub:
        raise BusinessException("OIDC 身份断言缺少合法主体标识 sub", code=ERR_UNAUTHORIZED, http_status=401)

    raw_uname = str(claims.get("preferred_username") or claims.get("email") or f"sso_{oidc_sub}")
    clean_uname = "".join(ch for ch in raw_uname.split("@")[0] if ch.isalnum() or ch in "_-")[:48]
    sub_suffix = hashlib.sha256(f"{oidc_sub}".encode("utf-8")).hexdigest()[:10]
    if len(clean_uname) < 3:
        clean_uname = f"sso_{sub_suffix}"
    display_name = str(claims.get("name") or clean_uname)[:64]

    raw_tid = str(claims.get("tenant_id") or settings.OIDC_DEFAULT_TENANT_ID or "default")
    tid = normalize_tenant_id(raw_tid, strict=False)
    tenant = db.get(Tenant, tid)
    if tenant is None and tid == "default":
        tenant = ensure_tenant_exists(db, "default")
    if tenant is None or not tenant.is_active:
        raise BusinessException(f"SSO 所属租户（{tid}）不存在或已停用", code=ERR_FORBIDDEN, http_status=403)

    with pg_scoped_tenant_tx_context(db, tid, allow_auth_lookup=True):
        # 严格按 (tenant_id, oidc_sub) 绑定匹配，绝不按 username 撞名接管存量本地或管理员账号
        user = db.scalar(select(User).where(User.tenant_id == tid, User.oidc_sub == oidc_sub))
        if user is None:
            candidate_uname = clean_uname
            # 若目标用户名已被本地/其他租户占用，自动切换至无冲突 SSO 专属命名空间
            if candidate_uname.lower() == "admin" or db.scalar(select(User.id).where(User.username == candidate_uname)) is not None:
                candidate_uname = f"sso_{tid[:16]}_{sub_suffix}"[:64]
            user = User(
                username=candidate_uname,
                password_hash=hash_password(secrets.token_urlsafe(24)),
                display_name=display_name,
                role="student",
                tenant_id=tid,
                oidc_sub=oidc_sub,
                is_active=True,
            )
            db.add(user)
            db.flush()
        elif not getattr(user, "is_active", True):
            raise BusinessException("该 SSO 对应账号已被管理员禁用", code=ERR_FORBIDDEN, http_status=403)

        user_out = UserOut.model_validate(user)
        user_id_val = user.id
        user_name_val = user.username
        user_role_val = user.role
        user_tid = get_user_tenant_id(user)
        record_audit_log(
            db,
            actor=user,
            action="auth.oidc_login",
            resource_type="user",
            resource_id=user_id_val,
            tenant_id=user_tid,
            detail={"oidc_sub": oidc_sub[:64]},
            request=request,
        )
        db.commit()

    access_token = create_access_token(user_id=user_id_val, username=user_name_val, role=user_role_val, tenant_id=user_tid)
    refresh_token, _rt_jti, _fid = create_refresh_token(
        user_id=user_id_val,
        username=user_name_val,
        role=user_role_val,
        tenant_id=user_tid,
    )
    _set_refresh_cookie(response, refresh_token)

    data = LoginData(
        access_token=access_token,
        expires_in=int(settings.JWT_EXPIRE_MINUTES) * 60,
        user=user_out,
    )
    return ok(data.model_dump(mode="json"), message="SSO 单点登录成功")
