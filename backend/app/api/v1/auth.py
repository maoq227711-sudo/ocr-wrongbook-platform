"""认证与用户信息路由（/api/v1/auth）：防垂直越权（教师注册强制邀请码）与并发唯一约束保护。"""

import hmac

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.rate_limit import enforce_rate_limit
from app.core.response import BusinessException, ERR_CONFLICT, ERR_FORBIDDEN, ERR_UNAUTHORIZED, ok
from app.core.security import create_access_token, get_current_user, hash_password, verify_password
from app.core.tenant import normalize_tenant_id
from app.infra.database import get_db
from app.models.user import User
from app.schemas.auth import LoginData, LoginRequest, RegisterRequest, UserOut

router = APIRouter(prefix="/auth", tags=["认证鉴权"])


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

    user = User(
        username=username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name.strip() or username,
        role=payload.role,
        tenant_id=normalize_tenant_id(payload.tenant_id),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise BusinessException("该用户名已被占用，请更换后重试", code=ERR_CONFLICT, http_status=409) from exc
    db.refresh(user)
    return ok(UserOut.model_validate(user).model_dump(mode="json"), message="注册成功")


@router.post("/login", summary="用户登录")
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    """校验用户名密码并签发 JWT Access Token。"""
    enforce_rate_limit(request, "auth_login", limit=60, window_seconds=60)
    user = db.scalar(select(User).where(User.username == payload.username.strip()))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise BusinessException("用户名或密码错误", code=ERR_UNAUTHORIZED, http_status=401)

    token = create_access_token(user_id=user.id, username=user.username, role=user.role)
    data = LoginData(access_token=token, user=UserOut.model_validate(user))
    return ok(data.model_dump(mode="json"), message="登录成功")


@router.get("/me", summary="获取当前登录用户信息")
def get_me(current_user: User = Depends(get_current_user)) -> dict:
    """基于 Bearer Token 返回当前账号信息与角色。"""
    return ok(UserOut.model_validate(current_user).model_dump(mode="json"))
