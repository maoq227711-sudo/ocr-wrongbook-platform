"""错题归集、多维检索、TF-IDF 查重、累加错次与 AI 诊断路由（/api/v1/questions）。"""

import io
import logging
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from PIL import Image
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.config import get_settings
from app.core.rate_limit import enforce_rate_limit
from app.core.response import BusinessException, ERR_NOT_FOUND, ERR_PAYLOAD_TOO_LARGE, ERR_VALIDATION, ok
from app.core.security import assert_owner_or_admin, get_current_user, sign_file_url
from app.core.tenant import get_user_tenant_id
from app.infra.cache import invalidate_user_analytics_cache
from app.infra.database import get_db
from app.infra.storage import StorageBackend, get_storage
from app.models.ocr_task import OcrTask
from app.models.question import WrongQuestion, question_tags
from app.models.tag import KnowledgeTag
from app.models.user import User
from app.schemas.question_business import (
    AiChatStreamRequest,
    AiSuggestRequest,
    DuplicateCheckRequest,
    IncrementWrongRequest,
    QuestionCreateRequest,
    QuestionOut,
    QuestionUpdateRequest,
)
from app.services.ai_helper import stream_ai_followup_chat, suggest_question_diagnosis
from app.services.dedup_service import find_similar_questions, normalize_stem
from app.services.langchain_agent import agent_memory_store
from app.services.vector_index import get_retriever

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/questions", tags=["错题本管理"])


def _serialize_question(question: WrongQuestion, mask_private_note: bool = False, tenant_id: str | None = None) -> dict:
    """序列化错题实体，对图片 URL 附加短时效租户绑定签名，并在教师跨用户只读查看时脱敏个人笔记。"""
    data = QuestionOut.model_validate(question).model_dump(mode="json")
    tid = tenant_id or getattr(getattr(question, "user", None), "tenant_id", None)
    data["source_img_url"] = sign_file_url(data.get("source_img_url"), tenant_id=tid, user_id=question.user_id)
    if mask_private_note:
        data["note_text"] = ""
    return data


def _escape_like(term: str) -> str:
    """转义 SQL LIKE 通配符，防止用户输入 % / _ 干扰检索。"""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _load_valid_tags(db: Session, tag_ids: list[int]) -> list[KnowledgeTag]:
    """按 ID 列表加载存在的知识点标签。"""
    if not tag_ids:
        return []
    unique_ids = list(dict.fromkeys(tag_ids))
    return list(db.scalars(select(KnowledgeTag).where(KnowledgeTag.id.in_(unique_ids))).all())


@router.post("/check-duplicate", summary="入库前实时文本相似度查重")
def check_duplicate(
    payload: DuplicateCheckRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """检索同科目历史错题，返回相似度 >= 0.85 的疑似重复题列表。"""
    similar = find_similar_questions(
        db=db,
        user_id=current_user.id,
        subject=payload.subject,
        stem_text=payload.stem_text,
        exclude_question_id=payload.exclude_question_id,
    )
    return ok({"has_duplicate": len(similar) > 0, "similar_questions": similar})


@router.post("/ai-suggest", summary="双模式 AI 错题分析（离线 113 类知识规则库 / 自定义 API Key 多模态看图解题）")
def ai_suggest(
    payload: AiSuggestRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """支持离线结构化考点-解法推荐，或凭用户自定义 API Key 调用大模型（可直读本人单题原图）。"""
    enforce_rate_limit(
        request,
        "ai_assist",
        limit=45,
        window_seconds=60,
        tenant_id=get_user_tenant_id(current_user),
        user_id=current_user.id,
    )
    if payload.mode == "custom_api" and not (payload.api_key or "").strip():
        raise BusinessException("使用自定义 API Key 模式时必须填写有效的 API Key", code=ERR_VALIDATION, http_status=400)

    tags = list(
        db.scalars(select(KnowledgeTag).where(KnowledgeTag.subject == payload.subject.strip())).all()
    )
    tag_dicts = [{"id": t.id, "name": t.name} for t in tags]

    # 仅在自定义/在线 LLM 模式下，经严格归属校验后读取当前单题裁剪原图供视觉模型分析
    image_bytes: bytes | None = None
    if payload.mode in {"custom_api", "auto"}:
        img_url: str | None = None
        if payload.task_id is not None:
            task = db.get(OcrTask, payload.task_id)
            if task is not None:
                assert_owner_or_admin(task.user_id, current_user)
                img_url = task.cropped_img_url
        elif payload.question_id is not None:
            q = db.get(WrongQuestion, payload.question_id)
            if q is not None:
                if current_user.role == "student":
                    assert_owner_or_admin(q.user_id, current_user)
                img_url = q.source_img_url

        parsed_url = StorageBackend.parse_api_url(img_url)
        if parsed_url is not None:
            try:
                image_bytes = get_storage().read_bytes(parsed_url[0], parsed_url[1])
            except Exception:
                image_bytes = None

    try:
        result = suggest_question_diagnosis(
            subject=payload.subject.strip(),
            stem_text=payload.stem_text,
            available_tags=tag_dicts,
            mode=payload.mode,
            custom_api_key=payload.api_key,
            custom_api_base=payload.api_base,
            custom_model=payload.model,
            image_bytes=image_bytes,
        )
    except RuntimeError as exc:
        raise BusinessException(str(exc), code=ERR_VALIDATION, http_status=400) from exc

    # 附加可插拔向量索引 RAG 召回参考源（知识规则 + 本人相似历史错题）
    retriever = get_retriever()
    kb_hits, kb_ms = retriever.search_knowledge_rules(
        query=payload.stem_text, subject=payload.subject.strip(), top_k=3
    )
    hist_hits, hist_ms = retriever.search_user_questions(
        db=db,
        user_id=current_user.id,
        query=payload.stem_text,
        subject=payload.subject.strip(),
        exclude_question_id=payload.question_id,
        top_k=2,
        enable_intent_routing=False,
    )
    result["rag_references"] = {
        "engine": retriever.stats().get("engine", "local_tfidf_l2_vector"),
        "retrieval_ms": round(kb_ms + hist_ms, 3),
        "knowledge_hits": kb_hits,
        "history_hits": hist_hits,
    }
    return ok(result)


@router.get("/semantic-search", summary="轻量级本地向量语义检索（联合检索 113 类知识库与本人错题库）")
def semantic_search_questions(
    q: str = Query(..., min_length=1, max_length=500, description="自然语言或考点关键词"),
    subject: str | None = Query(default=None),
    top_k: int = Query(default=5, ge=1, le=10),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """在可插拔向量检索器中执行低延迟语义召回，严格按当前登录用户隔离错题检索范围。"""
    retriever = get_retriever()
    kb_hits, kb_ms = retriever.search_knowledge_rules(query=q, subject=subject, top_k=min(top_k, 5))
    q_hits, q_ms = retriever.search_user_questions(
        db=db,
        user_id=current_user.id,
        query=q,
        subject=subject,
        top_k=top_k,
    )
    return ok(
        {
            "query": q,
            "tenant_id": get_user_tenant_id(current_user),
            "retrieval_ms": round(kb_ms + q_ms, 3),
            "knowledge_hits": kb_hits,
            "question_hits": q_hits,
        }
    )


@router.post("/ai-chat/stream", summary="SSE 流式多轮 AI 追问答疑（text/event-stream）")
def ai_chat_stream(
    payload: AiChatStreamRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    """支持在线大模型真实逐字流式推送与离线知识库流式分步答疑。"""
    enforce_rate_limit(
        request,
        "ai_assist",
        limit=45,
        window_seconds=60,
        tenant_id=get_user_tenant_id(current_user),
        user_id=current_user.id,
    )
    if payload.mode == "custom_api" and not (payload.api_key or "").strip():
        raise BusinessException("使用自定义 API Key 模式时必须填写有效的 API Key", code=ERR_VALIDATION, http_status=400)

    image_bytes: bytes | None = None
    if payload.mode in {"custom_api", "auto"}:
        img_url: str | None = None
        if payload.task_id is not None:
            task = db.get(OcrTask, payload.task_id)
            if task is not None:
                assert_owner_or_admin(task.user_id, current_user)
                img_url = task.cropped_img_url
        elif payload.question_id is not None:
            q = db.get(WrongQuestion, payload.question_id)
            if q is not None:
                if current_user.role == "student":
                    assert_owner_or_admin(q.user_id, current_user)
                img_url = q.source_img_url
        parsed_url = StorageBackend.parse_api_url(img_url)
        if parsed_url is not None:
            try:
                image_bytes = get_storage().read_bytes(parsed_url[0], parsed_url[1])
            except Exception:
                image_bytes = None

    generator = stream_ai_followup_chat(
        subject=payload.subject.strip(),
        stem_text=payload.stem_text,
        user_question=payload.question,
        history=[m.model_dump() for m in payload.history],
        mode=payload.mode,
        custom_api_key=payload.api_key,
        custom_api_base=payload.api_base,
        custom_model=payload.model,
        image_bytes=image_bytes,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("", summary="新建错题入库（含自动查重预警）")
def create_question(
    payload: QuestionCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """保存校对后的错题并自动初始化艾宾浩斯复习计划；若触发相似题预警且未选择忽略则一并返回提示。"""
    # 强制从归属本人校验通过的 OCR 任务派生原图路径，彻底封堵客户端任意传入他人 URL 的间接 IDOR
    source_img_url: str | None = None
    if payload.task_id is not None:
        task = db.get(OcrTask, payload.task_id)
        if task is None:
            raise BusinessException("关联的 OCR 识别任务不存在", code=ERR_NOT_FOUND, http_status=404)
        assert_owner_or_admin(task.user_id, current_user)
        source_img_url = task.cropped_img_url

    similar = find_similar_questions(
        db=db,
        user_id=current_user.id,
        subject=payload.subject,
        stem_text=payload.stem_text,
    )
    if similar and not payload.ignore_duplicate:
        return ok(
            {
                "created": False,
                "duplicate_warning": True,
                "question": None,
                "similar_questions": similar,
            },
            message="检测到高度相似的历史错题，建议累加错次或确认继续新建",
        )

    now = datetime.utcnow()
    question = WrongQuestion(
        user_id=current_user.id,
        task_id=payload.task_id,
        subject=payload.subject.strip(),
        question_type=payload.question_type,
        stem_text=payload.stem_text.strip(),
        normalized_stem=normalize_stem(payload.stem_text),
        answer_text=payload.answer_text.strip(),
        error_reason=payload.error_reason,
        note_text=payload.note_text.strip(),
        source_img_url=source_img_url,
        mastery_level=payload.mastery_level,
        wrong_count=1,
        review_stage=0,
        next_review_at=now + timedelta(days=1),
        created_at=now,
        updated_at=now,
    )
    question.tags = _load_valid_tags(db, payload.tag_ids)

    db.add(question)
    db.commit()
    db.refresh(question)
    invalidate_user_analytics_cache(current_user.id)

    return ok(
        {
            "created": True,
            "duplicate_warning": len(similar) > 0,
            "question": _serialize_question(question, tenant_id=get_user_tenant_id(current_user)),
            "similar_questions": similar,
        },
        message="错题已成功归集入库",
    )


@router.get("", summary="多维度组合检索错题列表")
def list_questions(
    subject: str | None = Query(default=None),
    tag_id: int | None = Query(default=None),
    question_type: str | None = Query(default=None),
    error_reason: str | None = Query(default=None),
    mastery_level: int | None = Query(default=None, ge=1, le=5),
    keyword: str | None = Query(default=None),
    sort_by: str = Query(default="created_at", description="排序字段: created_at | wrong_count | mastery_level"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=12, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """支持按学科、知识点（含子标签）、题型、错因、掌握度及关键词组合筛选错题。"""
    stmt = select(WrongQuestion)
    count_stmt = select(func.count(func.distinct(WrongQuestion.id)))

    if current_user.role != "admin":
        stmt = stmt.where(WrongQuestion.user_id == current_user.id)
        count_stmt = count_stmt.where(WrongQuestion.user_id == current_user.id)

    if subject:
        s = subject.strip()
        stmt = stmt.where(WrongQuestion.subject == s)
        count_stmt = count_stmt.where(WrongQuestion.subject == s)

    if question_type:
        stmt = stmt.where(WrongQuestion.question_type == question_type)
        count_stmt = count_stmt.where(WrongQuestion.question_type == question_type)

    if error_reason:
        stmt = stmt.where(WrongQuestion.error_reason == error_reason)
        count_stmt = count_stmt.where(WrongQuestion.error_reason == error_reason)

    if mastery_level is not None:
        stmt = stmt.where(WrongQuestion.mastery_level == mastery_level)
        count_stmt = count_stmt.where(WrongQuestion.mastery_level == mastery_level)

    if keyword and keyword.strip():
        kw = f"%{_escape_like(keyword.strip())}%"
        cond = or_(
            WrongQuestion.stem_text.ilike(kw, escape="\\"),
            WrongQuestion.answer_text.ilike(kw, escape="\\"),
            WrongQuestion.note_text.ilike(kw, escape="\\"),
        )
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    if tag_id is not None:
        # 选中一级章节标签时自动囊括其所有子标签
        child_ids = list(
            db.scalars(select(KnowledgeTag.id).where(KnowledgeTag.parent_id == tag_id)).all()
        )
        target_tag_ids = [tag_id, *child_ids]
        subq = select(question_tags.c.question_id).where(question_tags.c.tag_id.in_(target_tag_ids))
        stmt = stmt.where(WrongQuestion.id.in_(subq))
        count_stmt = count_stmt.where(WrongQuestion.id.in_(subq))

    if sort_by == "wrong_count":
        order_col = WrongQuestion.wrong_count.desc()
    elif sort_by == "mastery_level":
        order_col = WrongQuestion.mastery_level.asc()
    else:
        order_col = WrongQuestion.created_at.desc()

    total = int(db.scalar(count_stmt) or 0)
    rows = list(
        db.scalars(
            stmt.options(joinedload(WrongQuestion.user))
            .order_by(order_col, WrongQuestion.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).unique().all()
    )
    default_tid = get_user_tenant_id(current_user)
    return ok(
        {
            "items": [
                _serialize_question(
                    r,
                    tenant_id=get_user_tenant_id(r.user) if r.user is not None else default_tid,
                )
                for r in rows
            ],
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )


@router.get("/{question_id}", summary="获取单道错题详情")
def get_question(
    question_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """获取错题详情（学生严格隔离，教师跨用户只读查看时自动脱敏学生个人笔记）。"""
    question = db.get(WrongQuestion, question_id)
    if question is None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    if current_user.role == "student":
        assert_owner_or_admin(question.user_id, current_user)
    mask_note = current_user.role == "teacher" and question.user_id != current_user.id
    owner_tid = (
        get_user_tenant_id(current_user)
        if question.user_id == current_user.id
        else get_user_tenant_id(question.user) if question.user is not None else get_user_tenant_id(current_user)
    )
    return ok(_serialize_question(question, mask_private_note=mask_note, tenant_id=owner_tid))


@router.get("/{question_id}/similar", summary="基于 TF-IDF 向量相似度推荐同科目相似错题（举一反三）")
def get_similar_wrong_questions(
    question_id: int,
    top_k: int = Query(default=3, ge=1, le=10),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """在本人同科目错题库中检索语义/词项最接近的 Top K 同类错题，支撑举一反三串联复习。"""
    question = db.get(WrongQuestion, question_id)
    if question is None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    similar = find_similar_questions(
        db=db,
        user_id=question.user_id,
        subject=question.subject,
        stem_text=question.stem_text,
        exclude_question_id=question.id,
        threshold=0.18,
        top_k=top_k,
    )
    return ok({"items": similar})


@router.put("/{question_id}", summary="更新错题内容与标签")
def update_question(
    question_id: int,
    payload: QuestionUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """编辑题干、解析、错因、笔记、掌握度或知识点标签。"""
    question = db.get(WrongQuestion, question_id)
    if question is None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    if payload.subject is not None:
        question.subject = payload.subject.strip()
    if payload.question_type is not None:
        question.question_type = payload.question_type
    if payload.stem_text is not None:
        question.stem_text = payload.stem_text.strip()
        question.normalized_stem = normalize_stem(payload.stem_text)
    if payload.answer_text is not None:
        question.answer_text = payload.answer_text.strip()
    if payload.error_reason is not None:
        question.error_reason = payload.error_reason
    if payload.note_text is not None:
        question.note_text = payload.note_text.strip()
    if payload.mastery_level is not None:
        question.mastery_level = payload.mastery_level
    if payload.tag_ids is not None:
        question.tags = _load_valid_tags(db, payload.tag_ids)

    question.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(question)
    invalidate_user_analytics_cache(question.user_id)
    owner_tid = (
        get_user_tenant_id(current_user)
        if question.user_id == current_user.id
        else get_user_tenant_id(question.user) if question.user is not None else get_user_tenant_id(current_user)
    )
    return ok(_serialize_question(question, tenant_id=owner_tid), message="错题更新成功")


_ALLOWED_QUESTION_IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


@router.post("/{question_id}/image", summary="上传或更新单道错题的高清原题图片")
def upload_question_image(
    question_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """为错题补充或替换原题裁剪图片（严格归属校验 + 尺寸流式限流 + PIL 安全转码 PNG）。"""
    question = db.get(WrongQuestion, question_id)
    if question is None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    ext = Path(file.filename or "").suffix.lower()
    if ext not in _ALLOWED_QUESTION_IMG_EXTS:
        raise BusinessException("仅支持 JPG / PNG / WEBP / BMP 格式原题图片", code=ERR_VALIDATION, http_status=400)

    max_bytes = max(1, get_settings().MAX_UPLOAD_MB) * 1024 * 1024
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
            png_bytes = buf.getvalue()
    except Exception as exc:
        raise BusinessException("图片文件损坏或格式不受支持", code=ERR_VALIDATION, http_status=400) from exc

    _, img_url = get_storage().save_bytes("crops", png_bytes, ext=".png")
    question.source_img_url = img_url
    question.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(question)
    invalidate_user_analytics_cache(question.user_id)
    owner_tid = (
        get_user_tenant_id(current_user)
        if question.user_id == current_user.id
        else get_user_tenant_id(question.user) if question.user is not None else get_user_tenant_id(current_user)
    )
    return ok(_serialize_question(question, tenant_id=owner_tid), message="错题原题图片已保存，AI 检索与复习将实时同步展示")


@router.post("/{question_id}/increment-wrong", summary="合并相似错题：累加错次并重置复习计划")
def increment_wrong_count(
    question_id: int,
    payload: IncrementWrongRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """查重命中后引导用户合并至历史错题：wrong_count + 1 并重置艾宾浩斯遗忘曲线周期。"""
    question = db.get(WrongQuestion, question_id)
    if question is None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    now = datetime.utcnow()
    question.wrong_count += 1
    question.review_stage = 0
    question.mastery_level = max(question.mastery_level - 1, 1)
    question.next_review_at = now + timedelta(days=1)
    if payload.error_reason:
        question.error_reason = payload.error_reason
    if payload.note_text and payload.note_text.strip():
        stamp = now.strftime("%Y-%m-%d")
        append_text = f"[{stamp} 再次错题补充] {payload.note_text.strip()}"
        question.note_text = f"{question.note_text}\n{append_text}".strip()
    question.updated_at = now

    db.commit()
    db.refresh(question)
    invalidate_user_analytics_cache(question.user_id)
    owner_tid = (
        get_user_tenant_id(current_user)
        if question.user_id == current_user.id
        else get_user_tenant_id(question.user) if question.user is not None else get_user_tenant_id(current_user)
    )
    return ok(_serialize_question(question, tenant_id=owner_tid), message="已累加历史错题频次")


@router.delete("/{question_id}", summary="彻底删除错题（联动清理 DB、独占原图、Agent 记忆与缓存）")
def delete_question(
    question_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """四层联动硬删除本人错题：数据库记录、无引用独占磁盘原图、Agent 会话记忆及学情缓存。"""
    question = db.get(WrongQuestion, question_id)
    if question is None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    # 1. 删除前留存所属用户与原始图片路径，确保记忆与文件清理严格按原归属执行
    owner_id = question.user_id
    raw_img_url = question.source_img_url

    # 2. 物理删除数据库错题记录
    db.delete(question)
    db.commit()

    # 3. 仅当无其他错题或 OCR 任务继续引用时，物理删除磁盘独占原图
    if raw_img_url:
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
        if other_question_refs == 0 and ocr_task_refs == 0:
            parsed_url = StorageBackend.parse_api_url(raw_img_url)
            if parsed_url is not None:
                try:
                    get_storage().delete(parsed_url[0], parsed_url[1])
                except FileNotFoundError:
                    # 磁盘文件已不存在时静默忽略
                    pass
                except (OSError, BusinessException) as exc:
                    # 文件系统或路径校验异常记录告警，但不阻塞删题成功与后续记忆清理
                    logger.warning(
                        "清理孤儿原题图片失败 (question_id=%s, url=%s): %s",
                        question_id,
                        raw_img_url,
                        exc,
                    )

    # 4. 清除该用户所有 Agent 会话中的该错题记忆与历史引用
    agent_memory_store.purge_question(user_id=owner_id, question_id=question_id)

    # 5. 失效该用户的学情分析缓存
    invalidate_user_analytics_cache(owner_id)
    return ok({"deleted_id": question_id}, message="错题已彻底删除")
