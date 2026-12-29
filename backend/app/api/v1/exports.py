"""组卷篮 PDF / Word 复习卷导出路由（/api/v1/exports）。"""

from urllib.parse import quote

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.response import BusinessException, ERR_NOT_FOUND, ok
from app.core.security import assert_question_read_access, get_current_user, sign_file_url
from app.core.tenant import get_user_tenant_id
from app.infra.database import get_db
from app.models.question import WrongQuestion
from app.models.user import User
from app.schemas.question_business import ExportPaperRequest
from app.services.export_service import export_wrong_paper

router = APIRouter(prefix="/exports", tags=["组卷导出"])


@router.post("/paper", summary="一键导出自定义错题复习卷（PDF / Word）")
def export_paper(
    payload: ExportPaperRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """按前端组卷篮拖拽顺序组装错题，导出 A4 排版 PDF 或 Word 文档并返回下载链接。"""
    unique_ids = list(dict.fromkeys(payload.question_ids))
    rows = list(
        db.scalars(
            select(WrongQuestion)
            .options(selectinload(WrongQuestion.user))
            .where(WrongQuestion.id.in_(unique_ids), WrongQuestion.deleted_at.is_(None))
        ).all()
    )
    row_map = {q.id: q for q in rows}

    ordered_questions: list[WrongQuestion] = []
    for qid in unique_ids:
        q = row_map.get(qid)
        if q is None:
            raise BusinessException(f"组卷中包含不存在的错题 ID: {qid}", code=ERR_NOT_FOUND, http_status=404)
        # 统一执行跨租户与角色读权限守卫：管理员全局放行、学生仅本人、教师严格限定同租户
        assert_question_read_access(q, current_user)
        ordered_questions.append(q)

    # 教师导出全班高频讲评卷时，自动屏蔽学生个人隐私笔记
    effective_include_note = payload.include_note
    if current_user.role == "teacher" and any(q.user_id != current_user.id for q in ordered_questions):
        effective_include_note = False

    filename, base_url = export_wrong_paper(
        title=payload.title.strip(),
        questions=ordered_questions,
        fmt=payload.format,
        include_answer=payload.include_answer,
        include_note=effective_include_note,
        include_image=payload.include_image,
    )
    friendly_name = f"{payload.title.strip()}.{payload.format}"
    download_url = (
        sign_file_url(
            f"{base_url}?download_name={quote(friendly_name)}",
            tenant_id=get_user_tenant_id(current_user),
            user_id=current_user.id,
        )
        or base_url
    )

    return ok(
        {
            "filename": friendly_name,
            "stored_name": filename,
            "format": payload.format,
            "question_count": len(ordered_questions),
            "download_url": download_url,
        },
        message="试卷导出成功",
    )
