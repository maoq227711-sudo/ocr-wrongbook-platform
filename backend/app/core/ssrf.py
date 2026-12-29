"""统一出站 URL 安全校验器（SSRF 防护）：阻断私网 IPv4/IPv6、DNS 重绑定、内网容器名与跨网段重定向。"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

import httpx

from app.core.config import get_settings

# CGNAT 保留段（RFC 6598: 100.64.0.0/10）与本网段（0.0.0.0/8）在部分 Python 版本不计入 is_private，单独纳入拦截
_EXTRA_BLOCKED_NETS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

_DEV_LOCALHOST_HOSTS = frozenset({"127.0.0.1", "localhost"})


def _is_public_ip(ip_str: str) -> bool:
    """严格判断单个 IPv4/IPv6 地址是否为允许访问的公网单播地址。"""
    try:
        ip_obj = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return False

    # 处理 IPv4-mapped IPv6（如 ::ffff:127.0.0.1 / ::ffff:172.17.0.2）
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False

    if isinstance(ip_obj, ipaddress.IPv6Address) and getattr(ip_obj, "is_site_local", False):
        return False

    for net in _EXTRA_BLOCKED_NETS:
        if ip_obj.version == net.version and ip_obj in net:
            return False

    return bool(ip_obj.is_global)


def validate_outbound_url(api_base: str, *, allow_localhost_in_dev: bool = True) -> str:
    """校验 BYOK / 第三方外部接口地址，阻断 SSRF（私网 IP、IPv6 内网、DNS 解析内网、非 HTTPS 与生产本机地址）。"""
    clean = (api_base or "").strip().rstrip("/")
    if not clean:
        raise ValueError("外部接口地址不能为空")

    parsed = urlparse(clean)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()

    if not host or parsed.username is not None or parsed.password is not None:
        raise ValueError("接口地址格式非法，禁止包含凭据或空主机名")

    settings = get_settings()

    # 仅非生产开发模式允许显式本机 http://127.0.0.1 / http://localhost（用于本地 Ollama / vLLM 调试）
    if scheme == "http":
        if allow_localhost_in_dev and not settings.is_production_mode and host in _DEV_LOCALHOST_HOSTS:
            return clean
        raise ValueError("生产环境或公网调用仅支持安全的 https:// 外部服务地址")

    if scheme != "https":
        raise ValueError("外部接口地址仅支持安全的 https:// 协议")

    # 禁止直接将本机回环或常见保留名拼成 https 访问
    if host in _DEV_LOCALHOST_HOSTS or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("禁止向本机回环或内网保留域名发起外部请求")

    # 若主机名本身是 IP 字面量，直接按公网白名单判定
    try:
        ipaddress.ip_address(host)
    except ValueError:
        is_literal_ip = False
    else:
        is_literal_ip = True

    if is_literal_ip:
        if not _is_public_ip(host):
            raise ValueError("禁止访问私网、回环或保留 IP 地址（SSRF 防护拦截）")
        return clean

    # 对域名执行 DNS 解析，所有解析出的 A / AAAA 记录必须均为公网 IP（Fail-Closed）
    port = parsed.port or 443
    try:
        addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"无法安全解析外部服务域名 {host}，已拒绝请求（SSRF 防护）") from exc

    resolved_ips = {info[4][0] for info in addr_infos if info and info[4]}
    if not resolved_ips:
        raise ValueError(f"外部服务域名 {host} 未返回有效解析记录，已拒绝请求")

    for ip_str in resolved_ips:
        if not _is_public_ip(ip_str):
            raise ValueError(f"目标域名 {host} 解析到受保护内网/保留地址，已触发 SSRF 防护拦截")

    return clean


def build_safe_httpx_client(*, timeout: float = 45.0) -> httpx.Client:
    """构造禁用自动重定向的安全同步 HTTP 客户端，防范 301/302 跨网段重定向绕过 SSRF 校验。"""
    return httpx.Client(timeout=timeout, follow_redirects=False)


def build_safe_async_httpx_client(*, timeout: float = 60.0) -> httpx.AsyncClient:
    """构造禁用自动重定向的安全异步 HTTP 客户端，防范 301/302 跨网段重定向绕过 SSRF 校验。"""
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False)
