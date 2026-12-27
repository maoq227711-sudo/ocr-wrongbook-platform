"""试卷上传（支持图片与多页 PDF 流式限流拆页）、查询与安全删除路由（/api/v1/papers）。"""

import io
from pathlib import Path

import pypdfium2 as pdfium
from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.response import (
    BusinessException,
    ERR_NOT_FOUND,
    ERR_PAYLOAD_TOO_LARGE,
    ERR_VALIDATION,
    ok,
)
from app.core.security import assert_owner_or_admin, get_current_user, sign_file_url
from app.core.tenant import acquire_user_quota_lock, check_paper_quota, get_user_tenant_id
from app.infra.database import get_db
from app.infra.storage import StorageBackend, get_storage
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.question import WrongQuestion
from app.models.user import User
from app.schemas.paper_ocr import AutoSegmentRequest, OcrTaskOut, PaperOut
from app.services.question_segmenter import auto_segment_questions

router = APIRouter(prefix="/papers", tags=["试卷管理"])

ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
ALLOWED_PDF_EXTS = {".pdf"}
MAX_RENDERED_SIDE = 2400


def _sign_paper_dict(paper: ExamPaper, tenant_id: str | None = None) -> dict:
    """将试卷模型序列化并为所有受保护图片/文件 URL 附加短时效租户绑定 HMAC 签名。"""
    data = PaperOut.model_validate(paper).model_dump(mode="json")
    uid = paper.user_id
    data["file_url"] = sign_file_url(data.get("file_url"), tenant_id=tenant_id, user_id=uid) or data.get("file_url")
    signed_pages: list[dict] = []
    for p in data.get("pages_json") or []:
        page_copy = dict(p)
        if page_copy.get("img_url"):
            page_copy["img_url"] = sign_file_url(page_copy["img_url"], tenant_id=tenant_id, user_id=uid)
        signed_pages.append(page_copy)
    data["pages_json"] = signed_pages
    return data


def _sign_task_dict(task: OcrTask, tenant_id: str | None = None) -> dict:
    """序列化 OCR 任务并签名裁剪图与预处理图 URL。"""
    data = OcrTaskOut.model_validate(task).model_dump(mode="json")
    uid = task.user_id
    data["cropped_img_url"] = sign_file_url(data.get("cropped_img_url"), tenant_id=tenant_id, user_id=uid)
    data["preprocessed_img_url"] = sign_file_url(data.get("preprocessed_img_url"), tenant_id=tenant_id, user_id=uid)
    return data


def _read_upload_with_limit(upload: UploadFile, max_bytes: int) -> bytes:
    """分块流式读取上传内容，超出字节上限立即中止返回 413，防止超大文件耗尽内存。"""
    chunks: list[bytes] = []
    total = 0
    chunk_size = 512 * 1024
    while True:
        chunk = upload.file.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise BusinessException(
                f"文件大小超过上限（最大 {max_bytes // (1024 * 1024)} MB）",
                code=ERR_PAYLOAD_TOO_LARGE,
                http_status=413,
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _convert_image_to_png(raw_bytes: bytes) -> tuple[bytes, int, int]:
    """统一将上传图片校验并转为 RGB PNG，同时限制极端像素尺寸防内存爆表。"""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            if max(w, h) > MAX_RENDERED_SIDE * 2:
                scale = (MAX_RENDERED_SIDE * 2) / float(max(w, h))
                rgb = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
                w, h = rgb.size
            buf = io.BytesIO()
            rgb.save(buf, format="PNG")
            return buf.getvalue(), w, h
    except Exception as exc:
        raise BusinessException("图片文件损坏或格式不受支持", code=ERR_VALIDATION, http_status=400) from exc


def _split_pdf_to_pages(raw_bytes: bytes, max_pages: int = 20) -> list[tuple[bytes, int, int]]:
    """使用 pypdfium2 将 PDF 拆页渲染为高清 PNG 列表，使用 try/finally 严密释放原生句柄。"""
    pages_out: list[tuple[bytes, int, int]] = []
    doc = None
    try:
        doc = pdfium.PdfDocument(raw_bytes)
        total = len(doc)
        if total == 0:
            raise BusinessException("上传的 PDF 文档为空", code=ERR_VALIDATION, http_status=400)
        if total > max_pages:
            raise BusinessException(f"单份 PDF 最多支持 {max_pages} 页，请拆分后上传", code=ERR_VALIDATION, http_status=400)

        for idx in range(total):
            page = doc[idx]
            try:
                pw, ph = page.get_size()
                scale = min(2.0, MAX_RENDERED_SIDE / max(pw, ph, 1.0))
                bitmap = page.render(scale=max(0.5, scale))
                pil_img = bitmap.to_pil().convert("RGB")
                w, h = pil_img.size
                buf = io.BytesIO()
                pil_img.save(buf, format="PNG")
                pages_out.append((buf.getvalue(), w, h))
            finally:
                page.close()
    except BusinessException:
        raise
    except Exception as exc:
        raise BusinessException(f"PDF 拆页解析失败: {exc}", code=ERR_VALIDATION, http_status=400) from exc
    finally:
        if doc is not None:
            doc.close()
    return pages_out


@router.post("/upload", summary="上传试卷图片或多页 PDF（自动拆页）")
def upload_paper(
    file: UploadFile = File(..., description="试卷图片（JPG/PNG/WEBP）或 PDF 文件"),
    title: str = Form(default="", description="试卷标题"),
    subject: str = Form(..., description="所属学科"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """在同步线程池中流式限流读取并解析图片/PDF，全部校验通过后持久化；失败自动清理孤儿文件。"""
    clean_subject = subject.strip()
    if not clean_subject:
        raise BusinessException("所属学科不能为空", code=ERR_VALIDATION, http_status=400)

    settings = get_settings()
    orig_name = file.filename or "paper.png"
    ext = Path(orig_name).suffix.lower()

    if ext not in ALLOWED_IMAGE_EXTS and ext not in ALLOWED_PDF_EXTS:
        raise BusinessException("仅支持 JPG、PNG、WEBP 图片或 PDF 格式试卷", code=ERR_VALIDATION, http_status=400)

    max_bytes = settings.MAX_UPLOAD_MB * 1024 * 1024
    raw_bytes = _read_upload_with_limit(file, max_bytes)
    if not raw_bytes:
        raise BusinessException("上传文件内容为空", code=ERR_VALIDATION, http_status=400)

    # 先完成格式解码与 PDF 全部拆页，确认无误再落盘，避免失败留下孤儿对象
    if ext in ALLOWED_PDF_EXTS:
        file_type = "pdf"
        rendered_pages = _split_pdf_to_pages(raw_bytes)
    else:
        file_type = "image"
        rendered_pages = [_convert_image_to_png(raw_bytes)]

    storage = get_storage()
    saved_objects: list[tuple[str, str]] = []
    pages_meta: list[dict] = []

    try:
        with acquire_user_quota_lock(current_user.id):
            check_paper_quota(db, current_user)
            if file_type == "pdf":
                orig_name_saved, orig_url = storage.save_bytes("papers", raw_bytes, "pdf")
                saved_objects.append(("papers", orig_name_saved))
                for idx, (png_bytes, w, h) in enumerate(rendered_pages, start=1):
                    p_name, page_url = storage.save_bytes("papers", png_bytes, "png")
                    saved_objects.append(("papers", p_name))
                    pages_meta.append({"page_no": idx, "img_url": page_url, "width": w, "height": h})
            else:
                png_bytes, w, h = rendered_pages[0]
                p_name, orig_url = storage.save_bytes("papers", png_bytes, "png")
                saved_objects.append(("papers", p_name))
                pages_meta.append({"page_no": 1, "img_url": orig_url, "width": w, "height": h})

            clean_title = title.strip() or Path(orig_name).stem or "未命名试卷"
            paper = ExamPaper(
                user_id=current_user.id,
                title=clean_title[:200],
                subject=clean_subject[:64],
                file_url=orig_url,
                file_type=file_type,
                page_count=len(pages_meta),
                pages_json=pages_meta,
                status="READY",
            )
            db.add(paper)
            db.commit()
            db.refresh(paper)
    except Exception:
        db.rollback()
        for cat, fname in saved_objects:
            storage.delete(cat, fname)
        raise

    return ok(_sign_paper_dict(paper, tenant_id=get_user_tenant_id(current_user)), message="试卷上传成功")


@router.get("", summary="分页获取当前用户的试卷列表")
def list_papers(
    subject: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """按时间倒序分页返回当前用户上传的试卷列表。"""
    stmt = select(ExamPaper)
    count_stmt = select(func.count(ExamPaper.id))

    if current_user.role != "admin":
        stmt = stmt.where(ExamPaper.user_id == current_user.id)
        count_stmt = count_stmt.where(ExamPaper.user_id == current_user.id)

    if subject:
        stmt = stmt.where(ExamPaper.subject == subject.strip())
        count_stmt = count_stmt.where(ExamPaper.subject == subject.strip())

    total = int(db.scalar(count_stmt) or 0)
    rows = list(
        db.scalars(
            stmt.order_by(ExamPaper.created_at.desc(), ExamPaper.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    tid = get_user_tenant_id(current_user)
    return ok(
        {
            "items": [_sign_paper_dict(r, tenant_id=tid) for r in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )


@router.get("/{paper_id}", summary="获取试卷详情及关联 OCR 任务")
def get_paper_detail(
    paper_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """查看指定试卷详情与历史切题识别记录（严格校权）。"""
    paper = db.get(ExamPaper, paper_id)
    if paper is None:
        raise BusinessException("试卷不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(paper.user_id, current_user)

    tasks = list(
        db.scalars(select(OcrTask).where(OcrTask.paper_id == paper.id).order_by(OcrTask.id.desc())).all()
    )
    tid = get_user_tenant_id(current_user)
    data = _sign_paper_dict(paper, tenant_id=tid)
    data["tasks"] = [_sign_task_dict(t, tenant_id=tid) for t in tasks]
    return ok(data)


@router.post("/{paper_id}/auto-segment", summary="智能按题自动切分整页试卷")
def auto_segment_paper_page(
    paper_id: int,
    payload: AutoSegmentRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """对指定试卷页执行版面分析，自动识别每道独立题目的归一化切题框列表。"""
    paper = db.get(ExamPaper, paper_id)
    if paper is None:
        raise BusinessException("试卷不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(paper.user_id, current_user)

    pages = paper.pages_json or []
    page_entry = next((p for p in pages if int(p.get("page_no", 1)) == payload.page_no), None)
    if page_entry is None:
        raise BusinessException(f"试卷第 {payload.page_no} 页不存在", code=ERR_VALIDATION, http_status=400)

    parsed = StorageBackend.parse_api_url(page_entry.get("img_url"))
    if parsed is None:
        raise BusinessException("试卷页面文件路径无效", code=ERR_VALIDATION, http_status=400)

    page_bytes = get_storage().read_bytes(parsed[0], parsed[1])
    result = auto_segment_questions(page_bytes, preprocess_options=payload.preprocess_options.model_dump())
    return ok(result, message=f"已自动切分出 {result['question_count']} 道独立题目")


@router.delete("/{paper_id}", summary="删除试卷并清理未被错题引用的存储文件")
def delete_paper(
    paper_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """删除试卷与级联任务，保留仍被错题本引用的单题裁剪原图，防止已入库错题出现裂图。"""
    paper = db.get(ExamPaper, paper_id)
    if paper is None:
        raise BusinessException("试卷不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(paper.user_id, current_user)

    storage = get_storage()
    urls_to_clean: set[str] = {paper.file_url}
    for page_item in paper.pages_json or []:
        if page_item.get("img_url"):
            urls_to_clean.add(page_item["img_url"])
    for task in paper.ocr_tasks:
        if task.cropped_img_url:
            urls_to_clean.add(task.cropped_img_url)
        if task.preprocessed_img_url:
            urls_to_clean.add(task.preprocessed_img_url)

    # 排除仍被 wrong_questions.source_img_url 引用的单题裁剪原图
    referenced_urls = set(
        db.scalars(
            select(WrongQuestion.source_img_url).where(WrongQuestion.source_img_url.in_(list(urls_to_clean)))
        ).all()
    )
    safe_to_delete = urls_to_clean - referenced_urls

    db.delete(paper)
    db.commit()

    for url in safe_to_delete:
        parsed = StorageBackend.parse_api_url(url)
        if parsed is not None:
            storage.delete(parsed[0], parsed[1])

    return ok({"deleted_id": paper_id}, message="试卷已删除")
