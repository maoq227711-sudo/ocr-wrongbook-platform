"""操作审计日志写入服务：统一记录后台治理、租户变更、用户管控与敏感数据操作。"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.logging_config import get_current_request_id
from app.core.rate_limit import extract_client_ip
from app.core.tenant import get_user_tenant_id
from app.models.audit_log import AuditLog
from app.models.user import User


def record_audit_log(
    db: Session,
    *,
    actor: User | None,
    action: str,
    resource_type: str,
    resource_id: str | int = "",
    tenant_id: str | None = None,
    detail: dict[str, Any] | None = None,
    request: Request | None = None,
) -> AuditLog:
    """向 audit_logs 表追加一条操作审计记录（调用方负责 commit 或随当前事务一起提交）。"""
    resolved_tid = tenant_id or (get_user_tenant_id(actor) if actor is not None else "default")
    req_id = ""
    ip_addr = ""
    if request is not None:
        req_id = str(getattr(request.state, "request_id", "") or "")
        try:
            ip_addr = extract_client_ip(request)
        except Exception:
            ip_addr = ""
    if not req_id:
        cur = get_current_request_id()
        req_id = "" if cur == "-" else cur

    entry = AuditLog(
        actor_user_id=actor.id if actor is not None else None,
        actor_username=actor.username if actor is not None else "system",
        actor_role=actor.role if actor is not None else "system",
        tenant_id=resolved_tid,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        detail_json=detail or {},
        ip_address=ip_addr,
        request_id=req_id,
    )
    db.add(entry)
    return entry
