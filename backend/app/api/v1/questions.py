"""错题归集、多维检索、TF-IDF 查重、累加错次与 AI 诊断路由（/api/v1/questions）。"""

from datetime import timedelta

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.config import get_settings
from app.core.rate_limit import enforce_rate_limit
from app.core.response import BusinessException, ERR_NOT_FOUND, ERR_VALIDATION, ok
from app.core.security import assert_owner_or_admin, assert_question_read_access, get_current_user
from app.core.tenant import get_user_tenant_id
from app.core.time_utils import utcnow_naive
from app.infra.cache import invalidate_user_analytics_cache
from app.infra.database import get_db
from app.infra.storage import get_storage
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
    QuestionUpdateRequest,
)
from app.services.ai_helper import astream_ai_followup_chat, suggest_question_diagnosis
from app.services.dedup_service import find_similar_questions, normalize_stem
from app.services.langchain_agent import agent_memory_store
from app.services.question_service import (
    atomic_increment_wrong_count,
    cleanup_orphan_image_if_unreferenced,
    collect_descendant_tag_ids,
    convert_upload_to_png,
    escape_like,
    load_authorized_question_image,
    load_valid_tags,
    resolve_owner_tenant_id,
    serialize_question,
)
from app.services.vector_index import get_retriever, sync_question_embedding

router = APIRouter(prefix="/questions", tags=["错题本管理"])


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
    """支持离线结构化考点-解法推荐，或凭用户自定义 API Key 调用大模型（经严格归属/同租户校验后直读原图）。"""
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

    tag_stmt = select(KnowledgeTag).where(KnowledgeTag.subject == payload.subject.strip())
    if current_user.role != "admin":
        my_tid = get_user_tenant_id(current_user)
        tag_stmt = tag_stmt.where(or_(KnowledgeTag.tenant_id.is_(None), KnowledgeTag.tenant_id == my_tid))
    tags = list(db.scalars(tag_stmt).all())
    tag_dicts = [{"id": t.id, "name": t.name} for t in tags]

    image_bytes: bytes | None = None
    if payload.mode in {"custom_api", "auto"}:
        image_bytes = load_authorized_question_image(
            db, current_user, task_id=payload.task_id, question_id=payload.question_id
        )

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
async def ai_chat_stream(
    payload: AiChatStreamRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    """支持在线大模型真实逐字异步流式推送与离线知识库异步流式分步答疑（不阻塞同步线程池）。"""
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
        image_bytes = load_authorized_question_image(
            db, current_user, task_id=payload.task_id, question_id=payload.question_id
        )

    generator = astream_ai_followup_chat(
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

    now = utcnow_naive()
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
    tag_scope = None if current_user.role == "admin" else get_user_tenant_id(current_user)
    question.tags = load_valid_tags(db, payload.tag_ids, tenant_id=tag_scope)

    db.add(question)
    db.flush()
    sync_question_embedding(db, question)
    db.commit()
    db.refresh(question)
    invalidate_user_analytics_cache(current_user.id, tenant_id=get_user_tenant_id(current_user))

    return ok(
        {
            "created": True,
            "duplicate_warning": len(similar) > 0,
            "question": serialize_question(question, tenant_id=get_user_tenant_id(current_user)),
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
    """支持按学科、多级知识点树、题型、错因、掌握度及关键词组合筛选错题。"""
    stmt = select(WrongQuestion).where(WrongQuestion.deleted_at.is_(None))
    count_stmt = select(func.count(func.distinct(WrongQuestion.id))).where(WrongQuestion.deleted_at.is_(None))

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
        kw = f"%{escape_like(keyword.strip())}%"
        cond = or_(
            WrongQuestion.stem_text.ilike(kw, escape="\\"),
            WrongQuestion.answer_text.ilike(kw, escape="\\"),
            WrongQuestion.note_text.ilike(kw, escape="\\"),
        )
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    if tag_id is not None:
        # 递归覆盖任意层级（一级/二级/三级+）子知识点标签
        target_tag_ids = collect_descendant_tag_ids(db, tag_id)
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
        )
        .unique()
        .all()
    )
    return ok(
        {
            "items": [
                serialize_question(r, tenant_id=resolve_owner_tenant_id(r, current_user))
                for r in rows
            ],
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )


@router.get("/trash", summary="获取软删除错题回收站列表")
def list_deleted_questions(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """分页返回当前用户（或管理员全局）已软删除的错题，支持一键恢复或永久物理删除。"""
    stmt = select(WrongQuestion).where(WrongQuestion.deleted_at.is_not(None))
    count_stmt = select(func.count(WrongQuestion.id)).where(WrongQuestion.deleted_at.is_not(None))
    if current_user.role != "admin":
        stmt = stmt.where(WrongQuestion.user_id == current_user.id)
        count_stmt = count_stmt.where(WrongQuestion.user_id == current_user.id)

    total = int(db.scalar(count_stmt) or 0)
    rows = list(
        db.scalars(
            stmt.options(joinedload(WrongQuestion.user))
            .order_by(WrongQuestion.deleted_at.desc(), WrongQuestion.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .unique()
        .all()
    )
    items = []
    for r in rows:
        item = serialize_question(r, tenant_id=resolve_owner_tenant_id(r, current_user))
        item["deleted_at"] = r.deleted_at.isoformat() if r.deleted_at else None
        items.append(item)
    return ok({"items": items, "total": total, "page": page, "page_size": page_size})


@router.get("/{question_id}", summary="获取单道错题详情")
def get_question(
    question_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """获取错题详情（学生严格本人隔离，教师严格同租户只读并脱敏学生个人笔记）。"""
    question = db.get(WrongQuestion, question_id)
    if question is None or question.deleted_at is not None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_question_read_access(question, current_user)
    mask_note = current_user.role == "teacher" and question.user_id != current_user.id
    return ok(
        serialize_question(
            question,
            mask_private_note=mask_note,
            tenant_id=resolve_owner_tenant_id(question, current_user),
        )
    )


@router.get("/{question_id}/similar", summary="基于 TF-IDF 向量相似度推荐同科目相似错题（举一反三）")
def get_similar_wrong_questions(
    question_id: int,
    top_k: int = Query(default=3, ge=1, le=10),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """在本人同科目错题库中检索语义/词项最接近的 Top K 同类错题，支撑举一反三串联复习。"""
    question = db.get(WrongQuestion, question_id)
    if question is None or question.deleted_at is not None:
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
    if question is None or question.deleted_at is not None:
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
        tag_scope = None if current_user.role == "admin" else resolve_owner_tenant_id(question, current_user)
        question.tags = load_valid_tags(db, payload.tag_ids, tenant_id=tag_scope)

    question.updated_at = utcnow_naive()
    sync_question_embedding(db, question)
    db.commit()
    db.refresh(question)
    owner_tid = resolve_owner_tenant_id(question, current_user)
    invalidate_user_analytics_cache(question.user_id, tenant_id=owner_tid)
    return ok(
        serialize_question(question, tenant_id=owner_tid),
        message="错题更新成功",
    )


@router.post("/{question_id}/image", summary="上传或更新单道错题的高清原题图片")
def upload_question_image(
    question_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """为错题补充或替换原题裁剪图片（严格归属校验 + PIL 安全转码 PNG + 联动清理旧孤儿图）。"""
    question = db.get(WrongQuestion, question_id)
    if question is None or question.deleted_at is not None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    max_bytes = max(1, get_settings().MAX_UPLOAD_MB) * 1024 * 1024
    png_bytes = convert_upload_to_png(file, max_bytes=max_bytes)

    old_img_url = question.source_img_url
    storage = get_storage()
    new_fname, img_url = storage.save_bytes("crops", png_bytes, ext=".png")
    try:
        question.source_img_url = img_url
        question.updated_at = utcnow_naive()
        db.commit()
        db.refresh(question)
    except Exception:
        db.rollback()
        storage.delete("crops", new_fname)
        raise

    # 新图入库后联动清理无其他引用的旧孤儿图片
    if old_img_url and old_img_url != img_url:
        cleanup_orphan_image_if_unreferenced(db, old_img_url, context_id=question_id)

    owner_tid = resolve_owner_tenant_id(question, current_user)
    invalidate_user_analytics_cache(question.user_id, tenant_id=owner_tid)
    return ok(
        serialize_question(question, tenant_id=owner_tid),
        message="错题原题图片已保存，AI 检索与复习将实时同步展示",
    )


@router.post("/{question_id}/increment-wrong", summary="合并相似错题：SQL 原子累加错次并重置复习计划")
def increment_wrong_count(
    question_id: int,
    payload: IncrementWrongRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """查重命中后引导用户合并至历史错题：数据库级原子自增 wrong_count 并重置艾宾浩斯遗忘曲线周期。"""
    question = db.get(WrongQuestion, question_id)
    if question is None or question.deleted_at is not None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    question = atomic_increment_wrong_count(
        db,
        question,
        error_reason=payload.error_reason,
        note_text=payload.note_text,
    )
    owner_tid = resolve_owner_tenant_id(question, current_user)
    invalidate_user_analytics_cache(question.user_id, tenant_id=owner_tid)
    return ok(
        serialize_question(question, tenant_id=owner_tid),
        message="已累加历史错题频次",
    )


@router.post("/{question_id}/restore", summary="从回收站恢复已软删除的错题")
def restore_question(
    question_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """将回收站中的软删除错题恢复至错题本正常列表并刷新学情缓存。"""
    question = db.get(WrongQuestion, question_id)
    if question is None or question.deleted_at is None:
        raise BusinessException("回收站中未找到该错题", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    question.deleted_at = None
    question.updated_at = utcnow_naive()
    sync_question_embedding(db, question)
    db.commit()
    db.refresh(question)
    owner_tid = resolve_owner_tenant_id(question, current_user)
    invalidate_user_analytics_cache(question.user_id, tenant_id=owner_tid)
    return ok(
        serialize_question(question, tenant_id=owner_tid),
        message="错题已从回收站恢复",
    )


@router.delete("/{question_id}", summary="删除错题（默认软删除进回收站；permanent=true 彻底物理删除）")
def delete_question(
    question_id: int,
    permanent: bool = Query(default=False, description="是否永久物理删除（true 释放数据库与独占磁盘原图）"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """默认执行软删除移入回收站（同步清理 Agent 记忆与缓存）；传入 permanent=true 时四层彻底物理删除。"""
    question = db.get(WrongQuestion, question_id)
    if question is None:
        raise BusinessException("错题不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(question.user_id, current_user)

    owner_id = question.user_id
    owner_tid = resolve_owner_tenant_id(question, current_user)
    raw_img_url = question.source_img_url

    if permanent:
        db.delete(question)
        db.commit()
        cleanup_orphan_image_if_unreferenced(db, raw_img_url, context_id=question_id)
        agent_memory_store.purge_question(user_id=owner_id, question_id=question_id)
        invalidate_user_analytics_cache(owner_id, tenant_id=owner_tid)
        return ok({"deleted_id": question_id, "soft_deleted": False}, message="错题已彻底删除")

    if question.deleted_at is None:
        question.deleted_at = utcnow_naive()
        question.updated_at = utcnow_naive()
        db.commit()
    agent_memory_store.purge_question(user_id=owner_id, question_id=question_id)
    invalidate_user_analytics_cache(owner_id, tenant_id=owner_tid)
    return ok({"deleted_id": question_id, "soft_deleted": True}, message="错题已移入回收站，可随时恢复")
