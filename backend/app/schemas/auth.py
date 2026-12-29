"""用户认证相关 Pydantic Schema（含 bcrypt 72 字节 UTF-8 上限防护与教师邀请码字段）。"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _check_bcrypt_utf8_len(v: str) -> str:
    """校验密码 UTF-8 字节长度不超过 bcrypt 72 字节硬上限，避免长中文密码触发 500。"""
    if len(v.encode("utf-8")) > 72:
        raise ValueError("密码 UTF-8 编码长度不能超过 72 字节（中文约 24 字以内）")
    return v


class RegisterRequest(BaseModel):
    """用户注册入参。"""

    username: str = Field(..., min_length=3, max_length=64, description="登录用户名")
    password: str = Field(..., min_length=6, max_length=64, description="登录密码")
    display_name: str = Field(default="", max_length=64, description="展示昵称")
    role: Literal["student", "teacher"] = Field(default="student", description="账号角色（教师注册需校验邀请码）")
    invite_code: Optional[str] = Field(default=None, max_length=64, description="教师注册邀请码")
    tenant_id: str = Field(default="default", max_length=64, description="所属租户/学校命名空间")

    @field_validator("password")
    @classmethod
    def validate_password_bytes(cls, v: str) -> str:
        return _check_bcrypt_utf8_len(v)


class LoginRequest(BaseModel):
    """用户登录入参。"""

    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=64)

    @field_validator("password")
    @classmethod
    def validate_password_bytes(cls, v: str) -> str:
        return _check_bcrypt_utf8_len(v)


class UserOut(BaseModel):
    """对外返回的用户基础信息（严禁包含密码哈希）。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str
    role: str
    tenant_id: str = "default"
    created_at: datetime


class LoginData(BaseModel):
    """登录与令牌刷新成功响应载荷。"""

    access_token: str
    token_type: str = "bearer"
    expires_in: int = 1800
    user: UserOut


class RefreshRequest(BaseModel):
    """可选的刷新请求体（浏览器默认自动携带 HttpOnly Cookie，非浏览器客户端可传 body）。"""

    refresh_token: Optional[str] = Field(default=None, max_length=2048)


class PasswordResetRequest(BaseModel):
    """发起密码找回入参。"""

    username: str = Field(..., min_length=1, max_length=64, description="待找回密码的用户名")


class PasswordResetConfirmRequest(BaseModel):
    """提交重置令牌并设置新密码入参。"""

    token: str = Field(..., min_length=16, max_length=256, description="一次性重置令牌")
    new_password: str = Field(..., min_length=6, max_length=64, description="新登录密码")

    @field_validator("new_password")
    @classmethod
    def validate_new_password_bytes(cls, v: str) -> str:
        return _check_bcrypt_utf8_len(v)


class OidcCallbackRequest(BaseModel):
    """OIDC/SSO 授权码回调换票入参。"""

    code: str = Field(..., min_length=1, max_length=2048, description="IdP 返回的授权码")
    state: str = Field(..., min_length=8, max_length=256, description="一次性防 CSRF state")
