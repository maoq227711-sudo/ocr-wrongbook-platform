"""标准 OIDC / OAuth2 PKCE 单点登录（SSO）服务：双模式 Redis/内存一次性 state、PKCE S256 与 SSRF 防护。"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlencode

from app.core.config import get_settings
from app.core.ssrf import build_safe_httpx_client, validate_outbound_url

logger = logging.getLogger(__name__)

_OIDC_STATE_TTL_SECONDS = 300
_LUA_GETDEL = """
local val = redis.call('GET', KEYS[1])
if val then
  redis.call('DEL', KEYS[1])
end
return val
"""


class _OidcStateStore:
    """线程安全且支持 Redis 多 Worker 共享的一次性 OIDC state + PKCE code_verifier 存储。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: dict[str, tuple[str, float]] = {}
        self._redis_client: Any = None
        self._redis_checked = False

    def _get_redis(self) -> Any:
        settings = get_settings()
        if settings.CACHE_BACKEND != "redis":
            return None
        if not self._redis_checked:
            self._redis_checked = True
            try:
                import redis

                self._redis_client = redis.Redis.from_url(settings.CACHE_REDIS_URL, decode_responses=True)
            except Exception as exc:
                logger.warning("初始化 OIDC Redis state 存储失败，将降级至本地内存: %s", exc)
                self._redis_client = None
        return self._redis_client

    def issue(self) -> tuple[str, str, str]:
        """签发 (state, code_verifier, code_challenge_s256)。"""
        state = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")

        r_client = self._get_redis()
        if r_client is not None:
            try:
                r_client.setex(f"oidc:state:{state}", _OIDC_STATE_TTL_SECONDS, verifier)
                return state, verifier, challenge
            except Exception as exc:
                logger.warning("写入 OIDC Redis state 失败，回退进程内存: %s", exc)

        now = time.time()
        with self._lock:
            self._prune_locked(now)
            self._states[state] = (verifier, now + _OIDC_STATE_TTL_SECONDS)
        return state, verifier, challenge

    def consume(self, state: str) -> str | None:
        """原子单次消费 state，返回对应 code_verifier；不存在或过期返回 None。"""
        clean_state = (state or "").strip()
        if not clean_state:
            return None

        r_client = self._get_redis()
        if r_client is not None:
            try:
                val = r_client.eval(_LUA_GETDEL, 1, f"oidc:state:{clean_state}")
                if val:
                    return str(val)
            except Exception as exc:
                logger.warning("读取 OIDC Redis state 失败，回退进程内存: %s", exc)

        now = time.time()
        with self._lock:
            self._prune_locked(now)
            entry = self._states.pop(clean_state, None)
        if entry is None or entry[1] < now:
            return None
        return entry[0]

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, (_, exp) in self._states.items() if exp < now]
        for k in expired:
            self._states.pop(k, None)


oidc_state_store = _OidcStateStore()


def get_oidc_public_config() -> dict[str, Any]:
    """返回前端展示所需的公开 OIDC/SSO 状态（严禁泄露 client_secret）。"""
    settings = get_settings()
    enabled = bool(
        settings.OIDC_ENABLED
        and settings.OIDC_CLIENT_ID.strip()
        and settings.OIDC_AUTHORIZE_URL.strip()
        and settings.OIDC_TOKEN_URL.strip()
        and settings.OIDC_USERINFO_URL.strip()
        and settings.OIDC_REDIRECT_URI.strip()
    )
    return {
        "enabled": enabled,
        "provider_name": settings.OIDC_PROVIDER_NAME,
    }


def build_oidc_authorize_payload() -> dict[str, str]:
    """生成带 CSRF state 与 PKCE S256 挑战码的标准 OIDC 授权跳转地址。"""
    settings = get_settings()
    if not get_oidc_public_config()["enabled"]:
        raise ValueError("当前未启用 OIDC/SSO 单点登录")
    safe_auth_url = validate_outbound_url(settings.OIDC_AUTHORIZE_URL, allow_localhost_in_dev=True)
    state, _verifier, challenge = oidc_state_store.issue()
    params = urlencode(
        {
            "response_type": "code",
            "client_id": settings.OIDC_CLIENT_ID.strip(),
            "redirect_uri": settings.OIDC_REDIRECT_URI.strip(),
            "scope": settings.OIDC_SCOPES.strip() or "openid profile email",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    sep = "&" if "?" in safe_auth_url else "?"
    return {
        "authorize_url": f"{safe_auth_url}{sep}{params}",
        "state": state,
    }


def exchange_oidc_code_for_userinfo(code: str, code_verifier: str) -> dict[str, Any]:
    """用授权码与 PKCE verifier 向 IdP 换取 Access Token 并拉取 UserInfo 声明（全链路 SSRF 防护）。"""
    settings = get_settings()
    safe_token_url = validate_outbound_url(settings.OIDC_TOKEN_URL, allow_localhost_in_dev=True)
    safe_userinfo_url = validate_outbound_url(settings.OIDC_USERINFO_URL, allow_localhost_in_dev=True)

    with build_safe_httpx_client(timeout=20.0) as client:
        tok_resp = client.post(
            safe_token_url,
            data={
                "grant_type": "authorization_code",
                "code": code.strip(),
                "redirect_uri": settings.OIDC_REDIRECT_URI.strip(),
                "client_id": settings.OIDC_CLIENT_ID.strip(),
                "client_secret": settings.OIDC_CLIENT_SECRET.strip(),
                "code_verifier": code_verifier,
            },
            headers={"Accept": "application/json"},
        )
        tok_resp.raise_for_status()
        tok_data = tok_resp.json()
        access_token = str(tok_data.get("access_token") or "").strip()
        if not access_token:
            raise ValueError("OIDC 身份提供方未返回有效 access_token")

        ui_resp = client.get(
            safe_userinfo_url,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        ui_resp.raise_for_status()
        claims = ui_resp.json()
        if not isinstance(claims, dict) or not claims.get("sub"):
            raise ValueError("OIDC UserInfo 缺少必要用户标识 sub")
        return claims
