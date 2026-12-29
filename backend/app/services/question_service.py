"""错题领域服务层（QuestionService）：集中承载图片转码、孤儿文件清理、多级标签递归、原子自增与序列化。"""

from __future__ import annotations

import io
import logging
from datetime import timedelta
from pathlib import Path

from fastapi import UploadFile
from PIL import Image
from sqlalchemy import case, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.response import BusinessException, ERR_PAYLOAD_TOO_LARGE, ERR_VALIDATION
from app.core.security import assert_owner_or_admin, assert_question_read_access, sign_file_url
from app.core.tenant import get_user_tenant_id
from app.core.time_utils import utcnow_naive
from app.infra.storage import StorageBackend, get_storage
from app.models.ocr_task import OcrTask
from app.models.question import WrongQuestion
from app.models.tag import KnowledgeTag
from app.models.user import User
from app.schemas.question_business import QuestionOut

logger = logging.getLogger(__name__)

ALLOWED_QUESTION_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


def resolve_owner_tenant_id(question: WrongQuestion, current_user: User) -> str:
    """统一推导错题归属用户的租户标识，消除路由层重复三元推导。"""
    if question.user_id == current_user.id:
        return get_user_tenant_id(current_user)
    if question.user is not None:
        return get_user_tenant_id(question.user)
    return get_user_tenant_id(current_user)


def serialize_question(
    question: WrongQuestion,
    *,
    mask_private_note: bool = False,
    tenant_id: str | None = None,
) -> dict:
    """序列化错题实体，对图片 URL 附加短时效租户/用户绑定签名，并在教师跨用户只读查看时脱敏个人笔记。"""
    data = QuestionOut.model_validate(question).model_dump(mode="json")
    tid = tenant_id or getattr(getattr(question, "user", None), "tenant_id", None)
    data["source_img_url"] = sign_file_url(data.get("source_img_url"), tenant_id=tid, user_id=question.user_id)
    if mask_private_note:
        data["note_text"] = ""
    return data


def escape_like(term: str) -> str:
    """转义 SQL LIKE 通配符，防止用户输入 % / _ 干扰检索。"""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def load_valid_tags(db: Session, tag_ids: list[int], tenant_id: str | None = None) -> list[KnowledgeTag]:
    """按 ID 列表加载当前租户可见的有效知识点标签（tenant_id=None 时不限制租户，供管理员使用）。"""
    if not tag_ids:
        return []
    unique_ids = list(dict.fromkeys(tag_ids))
    stmt = select(KnowledgeTag).where(KnowledgeTag.id.in_(unique_ids))
    if tenant_id is not None:
        stmt = stmt.where(or_(KnowledgeTag.tenant_id.is_(None), KnowledgeTag.tenant_id == tenant_id))
    return list(db.scalars(stmt).all())


def collect_descendant_tag_ids(db: Session, root_tag_id: int) -> list[int]:
    """迭代 BFS 收集指定知识点标签及其全部后代标签 ID（支持任意三级及以上知识树并防环）。"""
    visited: set[int] = {root_tag_id}
    frontier: list[int] = [root_tag_id]
    while frontier:
        children = list(
            db.scalars(select(KnowledgeTag.id).where(KnowledgeTag.parent_id.in_(frontier))).all()
        )
        next_frontier = [cid for cid in children if cid not in visited]
        visited.update(next_frontier)
        frontier = next_frontier
    return list(visited)


def load_authorized_question_image(
    db: Session,
    current_user: User,
    *,
    task_id: int | None = None,
    question_id: int | None = None,
) -> bytes | None:
    """经严格归属与同租户校验后读取单题裁剪原图字节流（供视觉大模型分析/追问复用）。"""
    img_url: str | None = None
    if task_id is not None:
        task = db.get(OcrTask, task_id)
        if task is not None:
            assert_owner_or_admin(task.user_id, current_user)
            img_url = task.cropped_img_url
    elif question_id is not None:
        q = db.get(WrongQuestion, question_id)
        if q is not None and q.deleted_at is None:
            assert_question_read_access(q, current_user)
            img_url = q.source_img_url

    parsed_url = StorageBackend.parse_api_url(img_url)
    if parsed_url is None:
        return None
    try:
        return get_storage().read_bytes(parsed_url[0], parsed_url[1])
    except Exception:
        return None


def convert_upload_to_png(file: UploadFile, max_bytes: int) -> bytes:
    """流式校验上传原题图片体积与格式，并经 PIL 安全缩放转码为标准 RGB PNG。"""
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_QUESTION_IMG_EXTS:
        raise BusinessException("仅支持 JPG / PNG / WEBP / BMP 格式原题图片", code=ERR_VALIDATION, http_status=400)

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = file.file.read(512 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise BusinessException(
                f"图片大小超过上限（最大 {max_bytes // (1024 * 1024)} MB）",
                code=ERR_PAYLOAD_TOO_LARGE,
                http_status=413,
            )
        chunks.append(chunk)
    raw_bytes = b"".join(chunks)
    if not raw_bytes:
        raise BusinessException("上传的图片文件内容为空", code=ERR_VALIDATION, http_status=400)

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            max_side = 2400
            if max(w, h) > max_side:
                scale = max_side / float(max(w, h))
                rgb = rgb.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="PNG")
            return buf.getvalue()
    except Exception as exc:
        raise BusinessException("图片文件损坏或格式不受支持", code=ERR_VALIDATION, http_status=400) from exc


def cleanup_orphan_image_if_unreferenced(
    db: Session,
    raw_img_url: str | None,
    *,
    context_id: int,
) -> bool:
    """仅当磁盘原图无任何错题或 OCR 任务继续引用时物理删除，防止删题/换图留下孤儿文件。"""
    if not raw_img_url:
        return False
    other_question_refs = int(
        db.scalar(
            select(func.count(WrongQuestion.id)).where(WrongQuestion.source_img_url == raw_img_url)
        )
        or 0
    )
    ocr_task_refs = int(
        db.scalar(
            select(func.count(OcrTask.id)).where(
                or_(
                    OcrTask.cropped_img_url == raw_img_url,
                    OcrTask.preprocessed_img_url == raw_img_url,
                )
            )
        )
        or 0
    )
    if other_question_refs > 0 or ocr_task_refs > 0:
        return False

    parsed_url = StorageBackend.parse_api_url(raw_img_url)
    if parsed_url is None:
        return False
    try:
        get_storage().delete(parsed_url[0], parsed_url[1])
        return True
    except FileNotFoundError:
        return False
    except (OSError, BusinessException) as exc:
        logger.warning(
            "清理孤儿原题图片失败 (question_id=%s, url=%s): %s",
            context_id,
            raw_img_url,
            exc,
        )
        return False


def atomic_increment_wrong_count(
    db: Session,
    question: WrongQuestion,
    *,
    error_reason: str | None = None,
    note_text: str | None = None,
) -> WrongQuestion:
    """使用数据库级 SQL 原子表达式累加错次并重置复习计划，避免高并发读-改-写丢更新。"""
    now = utcnow_naive()
    values: dict = {
        "wrong_count": WrongQuestion.wrong_count + 1,
        "review_stage": 0,
        "mastery_level": case(
            (WrongQuestion.mastery_level > 1, WrongQuestion.mastery_level - 1),
            else_=1,
        ),
        "next_review_at": now + timedelta(days=1),
        "updated_at": now,
    }
    if error_reason:
        values["error_reason"] = error_reason
    if note_text and note_text.strip():
        stamp = now.strftime("%Y-%m-%d")
        append_text = f"[{stamp} 再次错题补充] {note_text.strip()}"
        values["note_text"] = case(
            (func.length(func.coalesce(WrongQuestion.note_text, "")) > 0, WrongQuestion.note_text + "\n" + append_text),
            else_=append_text,
        )

    db.execute(update(WrongQuestion).where(WrongQuestion.id == question.id).values(**values))
    db.commit()
    db.refresh(question)
    return question
