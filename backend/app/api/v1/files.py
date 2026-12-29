"""受控文件预览与下载路由（/api/v1/files）：强制 HMAC 短时效签名鉴权、防嗅探与非图片强制附件下载。"""

import mimetypes
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.core.response import BusinessException, ERR_FORBIDDEN, ERR_NOT_FOUND, ERR_UNAUTHORIZED
from app.core.security import bearer_scheme, decode_access_token, verify_file_signature
from app.core.tenant import assert_tenant_active, get_user_tenant_id, pg_auth_lookup_context
from app.infra.database import get_db
from app.infra.storage import get_storage, sanitize_category, sanitize_filename
from app.models.user import User

router = APIRouter(prefix="/files", tags=["文件访问"])

# 仅允许安全图片类型内联预览；PDF/Word 等文件一律强制 attachment 下载防止同源脚本风险
SAFE_INLINE_MIMES = {"image/png", "image/jpeg", "image/webp"}


@router.get("/{category}/{filename}", summary="凭短时效租户绑定签名预览图片或下载导出试卷")
def serve_file(
    category: str,
    filename: str,
    exp: int | None = Query(default=None, description="签名过期时间戳"),
    tid: str | None = Query(default=None, description="绑定租户标识"),
    uid: int | None = Query(default=None, description="绑定归属用户 ID"),
    sig: str | None = Query(default=None, description="HMAC-SHA256 访问签名"),
    download_name: str | None = Query(default=None, description="可选下载文件名"),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> Response:
    """校验短时效独立密钥 HMAC 签名（含租户/用户绑定）后返回文件流，防范跨租户 IDOR、路径穿越与同源内联 PDF 风险。"""
    cat = sanitize_category(category)
    name = sanitize_filename(filename)

    if not verify_file_signature(cat, name, exp, sig, tenant_id=tid, user_id=uid):
        raise BusinessException("文件访问凭证无效或已过期，请刷新页面重试", code=ERR_UNAUTHORIZED, http_status=401)

    # 只要请求携带了 Bearer Token，无条件校验其有效性（含登出黑名单）、用户存在性、租户启停状态及水平越权
    if credentials and credentials.credentials:
        payload = decode_access_token(credentials.credentials)
        sub = payload.get("sub")
        if not sub or not str(sub).isdigit():
            raise BusinessException("登录凭证缺少用户信息", code=ERR_UNAUTHORIZED, http_status=401)
        with pg_auth_lookup_context(db):
            viewer = db.get(User, int(sub))
        if viewer is None:
            raise BusinessException("当前用户不存在或已被移除", code=ERR_UNAUTHORIZED, http_status=401)
        if not getattr(viewer, "is_active", True):
            raise BusinessException("该账号已被管理员禁用，无权访问受保护文件", code=ERR_FORBIDDEN, http_status=403)
        if viewer.role != "admin":
            if not tid:
                raise BusinessException("文件访问链接缺少租户绑定标识", code=ERR_FORBIDDEN, http_status=403)
            viewer_tid = get_user_tenant_id(viewer)
            assert_tenant_active(db, viewer_tid, auto_create=False)
            if viewer_tid != tid.strip():
                raise BusinessException("无权跨租户访问受保护文件资源", code=ERR_FORBIDDEN, http_status=403)
            if viewer.role == "student" and uid is not None and viewer.id != uid:
                raise BusinessException("无权访问其他学生用户的受保护文件资源", code=ERR_FORBIDDEN, http_status=403)
    elif tid:
        # 仅凭短时效 HMAC 签名访问（如 <img> 标签直链）时，同样阻断已被停用租户的文件访问
        assert_tenant_active(db, tid, auto_create=False)

    storage = get_storage()
    ext = Path(name).suffix.lower()
    guessed, _ = mimetypes.guess_type(name)
    media_type = guessed or "application/octet-stream"

    headers: dict[str, str] = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=300",
    }

    # 非安全图片或导出文件强制以附件形式下载
    force_download = (
        cat == "exports"
        or bool(download_name)
        or ext not in {".png", ".jpg", ".jpeg", ".webp"}
        or media_type not in SAFE_INLINE_MIMES
    )
    if force_download:
        final_name = (download_name or name).replace("\r", "").replace("\n", "")
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(final_name)}"

    local_path = storage.resolve_local_path(cat, name)
    if local_path is not None:
        return FileResponse(path=str(local_path), media_type=media_type, headers=headers)

    try:
        data = storage.read_bytes(cat, name)
    except BusinessException:
        raise
    except Exception as exc:
        raise BusinessException("文件读取失败", code=ERR_NOT_FOUND, http_status=404) from exc

    return Response(content=data, media_type=media_type, headers=headers)
