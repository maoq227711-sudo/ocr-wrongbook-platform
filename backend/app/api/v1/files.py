"""受控文件预览与下载路由（/api/v1/files）：强制 HMAC 短时效签名鉴权、防嗅探与非图片强制附件下载。"""

import mimetypes
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, Response

from app.core.response import BusinessException, ERR_NOT_FOUND, ERR_UNAUTHORIZED
from app.core.security import verify_file_signature
from app.infra.storage import get_storage, sanitize_category, sanitize_filename

router = APIRouter(prefix="/files", tags=["文件访问"])

# 仅允许安全图片类型内联预览；PDF/Word 等文件一律强制 attachment 下载防止同源脚本风险
SAFE_INLINE_MIMES = {"image/png", "image/jpeg", "image/webp"}


@router.get("/{category}/{filename}", summary="凭短时效签名预览图片或下载导出试卷")
def serve_file(
    category: str,
    filename: str,
    exp: int | None = Query(default=None, description="签名过期时间戳"),
    sig: str | None = Query(default=None, description="HMAC-SHA256 访问签名"),
    download_name: str | None = Query(default=None, description="可选下载文件名"),
) -> Response:
    """校验短时效 HMAC 签名后返回文件流，严格防范跨用户 IDOR、路径穿越与同源内联 PDF 风险。"""
    cat = sanitize_category(category)
    name = sanitize_filename(filename)

    if not verify_file_signature(cat, name, exp, sig):
        raise BusinessException("文件访问凭证无效或已过期，请刷新页面重试", code=ERR_UNAUTHORIZED, http_status=401)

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
