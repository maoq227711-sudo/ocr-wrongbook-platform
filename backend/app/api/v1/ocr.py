"""OCR 异步识别任务派发、单查、批量轮询与防重入重试路由（/api/v1/ocr）。"""

from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.rate_limit import enforce_rate_limit
from app.core.response import BusinessException, ERR_CONFLICT, ERR_NOT_FOUND, ERR_VALIDATION, ok
from app.core.security import assert_owner_or_admin, get_current_user, sign_file_url
from app.core.tenant import acquire_tenant_quota_lock, check_ocr_quota_and_queue, get_user_tenant_id
from app.core.time_utils import utcnow_naive
from app.infra.database import get_db
from app.infra.storage import StorageBackend, get_storage
from app.infra.task_queue import get_task_queue
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.user import User
from app.schemas.paper_ocr import OcrSubmitRequest, OcrTaskOut
from app.services.question_segmenter import auto_segment_questions

router = APIRouter(prefix="/ocr", tags=["轻量OCR识别"])


def _resolve_owner_tenant_id(db: Session, owner_user_id: int, current_user: User) -> str:
    """解析资源归属租户：本人操作零额外查询，管理员跨用户操作按归属用户读取租户。"""
    if owner_user_id == current_user.id:
        return get_user_tenant_id(current_user)
    owner = db.get(User, owner_user_id)
    return get_user_tenant_id(owner) if owner is not None else get_user_tenant_id(current_user)


def _serialize_task(task: OcrTask, tenant_id: str | None = None) -> dict:
    """序列化 OCR 任务并为裁剪图/预处理图附加短时效租户绑定签名。"""
    data = OcrTaskOut.model_validate(task).model_dump(mode="json")
    data["cropped_img_url"] = sign_file_url(data.get("cropped_img_url"), tenant_id=tenant_id, user_id=task.user_id)
    data["preprocessed_img_url"] = sign_file_url(data.get("preprocessed_img_url"), tenant_id=tenant_id, user_id=task.user_id)
    return data


@router.post("/submit", summary="批量提交切题框选区域至异步 OCR 队列")
def submit_ocr_tasks(
    payload: OcrSubmitRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """为前端框选的多个归一化区域创建 PENDING 任务并立即异步投递（含限流与队列背压保护）。"""
    enforce_rate_limit(request, "ocr_submit", limit=40, window_seconds=60)

    paper = db.get(ExamPaper, payload.paper_id)
    if paper is None:
        raise BusinessException("关联试卷不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(paper.user_id, current_user)

    if payload.page_no < 1 or payload.page_no > paper.page_count:
        raise BusinessException(
            f"页码越界：该试卷共 {paper.page_count} 页",
            code=ERR_VALIDATION,
            http_status=400,
        )

    preprocess_dict = payload.preprocess_options.model_dump()
    effective_boxes = [box.model_dump() for box in payload.boxes]
    auto_split_pending = False

    # 整页自动切分彻底下沉到异步 Worker：HTTP 主线程不再同步执行整页 OCR，避免阻塞请求线程池与争抢推理锁
    if (
        payload.auto_split_if_fullpage
        and len(effective_boxes) == 1
        and effective_boxes[0]["w"] >= 0.78
        and effective_boxes[0]["h"] >= 0.72
    ):
        effective_boxes[0]["auto_split_pending"] = True
        auto_split_pending = True

    owner_user = current_user if paper.user_id == current_user.id else (db.get(User, paper.user_id) or current_user)
    owner_tid = get_user_tenant_id(owner_user)

    # 在租户锁下串行校验全局背压、单租户在途上限（503）与日配额（429）
    created_tasks: list[OcrTask] = []
    with acquire_tenant_quota_lock(owner_tid):
        check_ocr_quota_and_queue(db, owner_user, requested_count=len(effective_boxes))
        for box_dict in effective_boxes:
            task = OcrTask(
                user_id=paper.user_id,
                paper_id=paper.id,
                page_no=payload.page_no,
                crop_box_json=box_dict,
                preprocess_options_json=preprocess_dict,
                formula_enabled=payload.enable_formula,
                status="PENDING",
            )
            db.add(task)
            created_tasks.append(task)

        db.commit()
        for task in created_tasks:
            db.refresh(task)

    queue = get_task_queue()
    for task in created_tasks:
        queue.enqueue_ocr_task(task.id)

    msg = (
        "已提交整页异步智能拆题与识别任务，后台完成后将自动展开全部单题"
        if auto_split_pending
        else f"已提交 {len(created_tasks)} 个异步识别任务"
    )
    return ok(
        {
            "task_ids": [t.id for t in created_tasks],
            "auto_split_applied": False,
            "auto_split_pending": auto_split_pending,
            "tasks": [_serialize_task(t, tenant_id=owner_tid) for t in created_tasks],
        },
        message=msg,
    )


@router.get("/tasks/batch", summary="批量轮询多个 OCR 任务进度与结果")
def get_ocr_tasks_batch(
    ids: str = Query(..., description="逗号分隔的任务 ID 列表，例如 1,2,3"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """供前端单次轮询多个异步识别任务的状态与结果。"""
    raw_parts = [p.strip() for p in ids.split(",") if p.strip()]
    if not raw_parts or not all(p.isdigit() for p in raw_parts):
        raise BusinessException("任务 ID 列表格式无效，应为逗号分隔整数", code=ERR_VALIDATION, http_status=400)

    task_ids = [int(p) for p in raw_parts[:50]]
    tasks = list(db.scalars(select(OcrTask).where(OcrTask.id.in_(task_ids))).all())
    for task in tasks:
        assert_owner_or_admin(task.user_id, current_user)

    # 若父任务已在异步 Worker 中自动裂变出子题，批轮询自动合并返回全部子题（前端零改动无缝感知）
    expanded_ids: list[int] = []
    seen_ids: set[int] = set()
    initial_map = {t.id: t for t in tasks}
    extra_child_ids: list[int] = []
    for tid in task_ids:
        if tid not in seen_ids:
            expanded_ids.append(tid)
            seen_ids.add(tid)
        parent_obj = initial_map.get(tid)
        if parent_obj is not None and isinstance(parent_obj.crop_box_json, dict):
            for cid in parent_obj.crop_box_json.get("split_child_ids") or []:
                if isinstance(cid, int) and cid > 0 and cid not in seen_ids:
                    expanded_ids.append(cid)
                    seen_ids.add(cid)
                    extra_child_ids.append(cid)

    if extra_child_ids:
        child_tasks = list(db.scalars(select(OcrTask).where(OcrTask.id.in_(extra_child_ids[:200]))).all())
        for ct in child_tasks:
            assert_owner_or_admin(ct.user_id, current_user)
            tasks.append(ct)

    owner_ids = {t.user_id for t in tasks if t.user_id != current_user.id}
    tid_map: dict[int, str] = {current_user.id: get_user_tenant_id(current_user)}
    if owner_ids:
        for u in db.scalars(select(User).where(User.id.in_(list(owner_ids)))).all():
            tid_map[u.id] = get_user_tenant_id(u)

    task_map = {t.id: _serialize_task(t, tenant_id=tid_map.get(t.user_id, get_user_tenant_id(current_user))) for t in tasks}
    ordered = [task_map[tid] for tid in expanded_ids if tid in task_map]
    return ok({"tasks": ordered})


@router.get("/tasks/{task_id}", summary="查询单个 OCR 任务详情")
def get_ocr_task(
    task_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """获取单个 OCR 任务的实时状态、识别文本、逐行置信度及分阶段耗时。"""
    task = db.get(OcrTask, task_id)
    if task is None:
        raise BusinessException("OCR 任务不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(task.user_id, current_user)
    return ok(_serialize_task(task, tenant_id=_resolve_owner_tenant_id(db, task.user_id, current_user)))


@router.post("/tasks/{task_id}/retry", summary="重新触发 OCR 异步识别任务（防并发重入与配额绕过）")
def retry_ocr_task(
    task_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """将已结束（FAILED/SUCCESS）的 OCR 任务原子重置为 PENDING 并受限流/租户配额保护后重新入队。"""
    enforce_rate_limit(request, "ocr_retry", limit=30, window_seconds=60)
    task = db.get(OcrTask, task_id)
    if task is None:
        raise BusinessException("OCR 任务不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(task.user_id, current_user)

    owner_user = current_user if task.user_id == current_user.id else (db.get(User, task.user_id) or current_user)
    owner_tid = get_user_tenant_id(owner_user)

    with acquire_tenant_quota_lock(owner_tid):
        check_ocr_quota_and_queue(db, owner_user, requested_count=1)
        # 原子条件更新防双并发重入：仅当状态非 PENDING/PROCESSING 时允许重置入队
        now = utcnow_naive()
        res = db.execute(
            update(OcrTask)
            .where(OcrTask.id == task_id, OcrTask.status.notin_(["PENDING", "PROCESSING"]))
            .values(status="PENDING", error_message=None, updated_at=now)
        )
        if res.rowcount != 1:
            db.rollback()
            raise BusinessException("该任务正在排队或识别中，请勿重复提交", code=ERR_CONFLICT, http_status=409)
        db.commit()
        db.refresh(task)

    get_task_queue().enqueue_ocr_task(task.id)
    return ok(_serialize_task(task, tenant_id=owner_tid), message="任务已重新提交")


@router.post("/tasks/{task_id}/split", summary="将含多道题的大选框任务自动按题拆分为多道独立任务")
def split_ocr_task_into_questions(
    task_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """在校对台发现某任务包含整页或多道题时，按题号自动将其子区域切分为多道独立单题并重新入队。"""
    task = db.get(OcrTask, task_id)
    if task is None:
        raise BusinessException("OCR 任务不存在", code=ERR_NOT_FOUND, http_status=404)
    assert_owner_or_admin(task.user_id, current_user)

    paper = db.get(ExamPaper, task.paper_id)
    if paper is None:
        raise BusinessException("关联试卷不存在", code=ERR_NOT_FOUND, http_status=404)

    pages = paper.pages_json or []
    page_entry = next((p for p in pages if int(p.get("page_no", 1)) == task.page_no), None)
    parsed = StorageBackend.parse_api_url(page_entry.get("img_url")) if page_entry else None
    if parsed is None:
        raise BusinessException("试卷页面文件不存在", code=ERR_NOT_FOUND, http_status=404)

    # 在当前任务裁剪区域内自动切分，再将子框归一化坐标映射回原整页坐标系
    from app.services.image_preprocess import crop_normalized_box, decode_image_bytes, encode_image_png

    page_bytes = get_storage().read_bytes(parsed[0], parsed[1])
    parent_box = task.crop_box_json or {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
    cropped_bgr = crop_normalized_box(decode_image_bytes(page_bytes), parent_box)
    seg = auto_segment_questions(encode_image_png(cropped_bgr), preprocess_options=task.preprocess_options_json)

    if seg["question_count"] <= 1:
        raise BusinessException("当前区域仅检测到 1 道题，无需继续拆分", code=ERR_VALIDATION, http_status=400)

    px = float(parent_box.get("x", 0.0))
    py = float(parent_box.get("y", 0.0))
    pw = float(parent_box.get("w", 1.0))
    ph = float(parent_box.get("h", 1.0))

    owner_user = current_user if task.user_id == current_user.id else (db.get(User, task.user_id) or current_user)
    owner_tid = get_user_tenant_id(owner_user)

    new_tasks: list[OcrTask] = []
    with acquire_tenant_quota_lock(owner_tid):
        check_ocr_quota_and_queue(db, owner_user, requested_count=len(seg["boxes"]))
        for sub in seg["boxes"]:
            mapped_box = {
                "x": round(max(0.0, min(0.99, px + sub["x"] * pw)), 4),
                "y": round(max(0.0, min(0.99, py + sub["y"] * ph)), 4),
                "w": round(max(0.02, min(1.0 - max(0.0, px + sub["x"] * pw), sub["w"] * pw)), 4),
                "h": round(max(0.02, min(1.0 - max(0.0, py + sub["y"] * ph), sub["h"] * ph)), 4),
                "label": sub.get("label"),
            }
            nt = OcrTask(
                user_id=task.user_id,
                paper_id=task.paper_id,
                page_no=task.page_no,
                crop_box_json=mapped_box,
                preprocess_options_json=task.preprocess_options_json,
                formula_enabled=task.formula_enabled,
                status="PENDING",
            )
            db.add(nt)
            new_tasks.append(nt)

        db.commit()
        for nt in new_tasks:
            db.refresh(nt)

    queue = get_task_queue()
    for nt in new_tasks:
        queue.enqueue_ocr_task(nt.id)

    return ok(
        {
            "task_ids": [t.id for t in new_tasks],
            "tasks": [_serialize_task(t, tenant_id=owner_tid) for t in new_tasks],
        },
        message=f"已成功拆分为 {len(new_tasks)} 道独立单题，正在后台裁剪与识别",
    )
