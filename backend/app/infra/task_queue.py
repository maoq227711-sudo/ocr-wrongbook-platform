"""双模式异步任务队列抽象层：本地线程池队列（LocalThreadQueue）+ 生产 Celery 适配器（CeleryQueue）。

增强特性：
1. 整页自动切分完全异步下沉至 Worker 执行，彻底释放 Web 主线程；
2. 严格区分不可重试业务错误与可重试瞬时 I/O 错误，真实触发 Celery `self.retry` 与本地指数退避重试；
3. 提供超时僵死 `PROCESSING` 任务原子回收重入队能力。
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import lru_cache

from sqlalchemy import select, update
from sqlalchemy.exc import DisconnectionError, OperationalError

from app.core.config import get_settings
from app.core.tenant import (
    acquire_tenant_quota_lock,
    check_ocr_quota_and_queue,
    get_user_tenant_id,
    pg_worker_bypass_context,
)
from app.core.time_utils import utcnow_naive
from app.infra.database import SessionLocal
from app.infra.storage import StorageBackend, get_storage
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.models.user import User
from app.services.ocr_pipeline import run_ocr_on_bytes

logger = logging.getLogger(__name__)


class RetryableOcrTaskError(RuntimeError):
    """标识可重试的瞬时基础设施故障（对象存储超时、数据库连接闪断、网络瞬断等）。"""


def _is_retryable_exception(exc: Exception) -> bool:
    """严格区分瞬时 I/O/基础设施异常（可重试）与永久业务/文件缺失异常（立即 FAILED）。"""
    # 明确排除不可重试的永久文件系统错误
    if isinstance(exc, (FileNotFoundError, PermissionError, IsADirectoryError, NotADirectoryError)):
        return False
    if isinstance(
        exc,
        (
            RetryableOcrTaskError,
            TimeoutError,
            ConnectionError,
            OperationalError,
            DisconnectionError,
        ),
    ):
        return True
    # 仅保留非文件缺失类的底层 I/O 瞬断（如 BrokenPipeError/BlockingIOError 等）
    if isinstance(exc, OSError) and getattr(exc, "errno", None) not in {2, 13, 20, 21}:
        return True
    # 识别 MinIO / urllib3 / httpx 常见瞬时网络与 5xx 异常（避免在本地模式强制依赖第三方异常类导入）
    mod_name = type(exc).__module__.lower()
    cls_name = type(exc).__name__.lower()
    if any(k in mod_name for k in ("urllib3", "httpx", "httpcore", "minio", "redis")) and any(
        k in cls_name for k in ("timeout", "connection", "network", "protocol", "s3error", "pool")
    ):
        s3_code = str(getattr(exc, "code", "") or "")
        if s3_code in {"NoSuchKey", "NoSuchBucket", "NoSuchObject", "AccessDenied"}:
            return False
        return True
    # 检查被业务包装层转发的底层瞬时原因链
    cause = getattr(exc, "__cause__", None)
    if isinstance(cause, Exception) and cause is not exc:
        return _is_retryable_exception(cause)
    return False


def _maybe_expand_fullpage_task_in_worker(
    task_id: int,
    user_id: int,
    paper_id: int,
    page_no: int,
    page_bytes: bytes,
    crop_box_json: dict,
    preprocess_options_json: dict,
    formula_enabled: bool,
) -> tuple[dict, list[int]]:
    """在异步 Worker 中执行整页自动按题切分，并在租户配额保护下将多题裂变为独立子任务。"""
    if not isinstance(crop_box_json, dict) or not crop_box_json.get("auto_split_pending"):
        return crop_box_json, []

    from app.services.question_segmenter import auto_segment_questions

    base_box = {k: v for k, v in crop_box_json.items() if k != "auto_split_pending"}
    try:
        seg = auto_segment_questions(page_bytes, preprocess_options=preprocess_options_json)
    except Exception as exc:
        logger.warning("Worker 整页自动切分失败，回退整页原框识别 task_id=%s: %s", task_id, exc)
        with SessionLocal() as db:
            with pg_worker_bypass_context(db):
                cur = db.get(OcrTask, task_id)
                if cur is not None:
                    cur.crop_box_json = base_box
                    cur.updated_at = utcnow_naive()
                    db.commit()
        return base_box, []

    boxes = seg.get("boxes") or []
    if int(seg.get("question_count", 0)) < 2 or len(boxes) < 2:
        with SessionLocal() as db:
            with pg_worker_bypass_context(db):
                cur = db.get(OcrTask, task_id)
                if cur is not None:
                    cur.crop_box_json = base_box
                    cur.updated_at = utcnow_naive()
                    db.commit()
        return base_box, []

    first_box = {
        "x": boxes[0]["x"],
        "y": boxes[0]["y"],
        "w": boxes[0]["w"],
        "h": boxes[0]["h"],
        "label": boxes[0].get("label"),
    }
    remaining = boxes[1:20]
    child_ids: list[int] = []

    with SessionLocal() as db:
        from app.core.response import BusinessException

        with pg_worker_bypass_context(db):
            owner = db.get(User, user_id)
            if owner is None:
                cur = db.get(OcrTask, task_id)
                if cur is not None:
                    cur.crop_box_json = base_box
                    cur.updated_at = utcnow_naive()
                    db.commit()
                return base_box, []
            owner_tid = get_user_tenant_id(owner)

        with acquire_tenant_quota_lock(owner_tid):
            with pg_worker_bypass_context(db):
                # 仅因配额/队列业务限流逐项递减允许裂变数，不吞并数据库异常
                allowed_extra = len(remaining)
                while allowed_extra > 0:
                    try:
                        check_ocr_quota_and_queue(db, owner, requested_count=allowed_extra)
                        break
                    except BusinessException:
                        allowed_extra -= 1

                # 若剩余配额不足以拆出任何子题，保留原始整页识别框而非缩小为第 1 题导致后半页静默丢题
                if allowed_extra == 0:
                    fallback_box = dict(base_box)
                    fallback_box["split_skipped_reason"] = "quota_exhausted"
                    cur = db.get(OcrTask, task_id)
                    if cur is not None:
                        cur.crop_box_json = fallback_box
                        cur.updated_at = utcnow_naive()
                        db.commit()
                    return fallback_box, []

                new_children: list[OcrTask] = []
                for sub in remaining[:allowed_extra]:
                    child_box = {
                        "x": sub["x"],
                        "y": sub["y"],
                        "w": sub["w"],
                        "h": sub["h"],
                        "label": sub.get("label"),
                        "parent_task_id": task_id,
                    }
                    ct = OcrTask(
                        user_id=user_id,
                        paper_id=paper_id,
                        page_no=page_no,
                        crop_box_json=child_box,
                        preprocess_options_json=preprocess_options_json,
                        formula_enabled=formula_enabled,
                        status="PENDING",
                    )
                    db.add(ct)
                    new_children.append(ct)
                db.flush()
                child_ids = [ct.id for ct in new_children]
                if child_ids:
                    first_box["split_child_ids"] = child_ids
                if allowed_extra < len(remaining):
                    first_box["split_truncated"] = True

                cur = db.get(OcrTask, task_id)
                if cur is not None:
                    cur.crop_box_json = first_box
                    cur.updated_at = utcnow_naive()
                db.commit()

    return first_box, child_ids


def process_ocr_task(task_id: int, attempt: int = 0, max_retries: int = 0) -> None:
    """核心 OCR Worker 任务执行函数：原子 CAS 抢占 PENDING -> PROCESSING -> SUCCESS / FAILED（瞬时故障按策略重抛触发重试）。"""
    saved_objects: list[tuple[str, str]] = []
    storage = get_storage()
    child_ids_to_enqueue: list[int] = []

    with SessionLocal() as db:
        with pg_worker_bypass_context(db):
            # 原子 CAS 抢占 PENDING，杜绝多 Worker 重复执行、重复裂变子题或覆写已完成 SUCCESS 任务
            claim_res = db.execute(
                update(OcrTask)
                .where(OcrTask.id == task_id, OcrTask.status == "PENDING")
                .values(status="PROCESSING", error_message=None, updated_at=utcnow_naive())
            )
            db.commit()
            if (claim_res.rowcount or 0) != 1:
                logger.info("OCR 任务不存在或已被其他 Worker 抢占/处理，跳过执行: task_id=%s", task_id)
                return
            task = db.get(OcrTask, task_id)
            if task is None:
                return

        try:
            with pg_worker_bypass_context(db):
                paper = db.get(ExamPaper, task.paper_id)
                if paper is None:
                    raise ValueError(f"关联试卷不存在: paper_id={task.paper_id}")
                pages = paper.pages_json or []
                user_id = task.user_id
                paper_id = task.paper_id
                page_no = task.page_no
                crop_box_json = dict(task.crop_box_json or {})
                preprocess_options_json = dict(task.preprocess_options_json or {})
                formula_enabled = bool(task.formula_enabled)

            page_entry = next((p for p in pages if int(p.get("page_no", 1)) == page_no), None)
            if page_entry is None:
                raise ValueError(f"试卷第 {page_no} 页图片不存在")

            parsed = StorageBackend.parse_api_url(page_entry.get("img_url"))
            if parsed is None:
                raise ValueError("试卷页面存储路径无效")

            page_bytes = storage.read_bytes(parsed[0], parsed[1])

            # 若为整页自动切分任务，在异步 Worker 内完成拆题并裂变子任务（Web 线程零阻塞）
            crop_box_json, child_ids_to_enqueue = _maybe_expand_fullpage_task_in_worker(
                task_id=task_id,
                user_id=user_id,
                paper_id=paper_id,
                page_no=page_no,
                page_bytes=page_bytes,
                crop_box_json=crop_box_json,
                preprocess_options_json=preprocess_options_json,
                formula_enabled=formula_enabled,
            )
            if child_ids_to_enqueue:
                queue = get_task_queue()
                for cid in child_ids_to_enqueue:
                    try:
                        queue.enqueue_ocr_task(cid)
                    except Exception as enq_exc:
                        logger.warning("裂变子任务入队暂失败（将由僵死巡检补入队）child_task_id=%s: %s", cid, enq_exc)

            result = run_ocr_on_bytes(
                page_img_bytes=page_bytes,
                crop_box=crop_box_json,
                preprocess_options=preprocess_options_json,
                enable_formula=formula_enabled,
            )

            cropped_name, cropped_url = storage.save_bytes("crops", result.cropped_png, "png")
            saved_objects.append(("crops", cropped_name))
            pre_name, preprocessed_url = storage.save_bytes("preprocessed", result.preprocessed_png, "png")
            saved_objects.append(("preprocessed", pre_name))

            with pg_worker_bypass_context(db):
                # 重新确认任务在推理期间未被并发删除
                fresh_task = db.get(OcrTask, task_id)
                if fresh_task is None:
                    for cat, fname in saved_objects:
                        storage.delete(cat, fname)
                    return

                fresh_task.cropped_img_url = cropped_url
                fresh_task.preprocessed_img_url = preprocessed_url
                fresh_task.raw_ocr_json = result.raw_ocr_json
                fresh_task.avg_confidence = result.avg_confidence
                fresh_task.preprocess_ms = result.preprocess_ms
                fresh_task.ocr_ms = result.ocr_ms
                fresh_task.latency_ms = result.latency_ms
                fresh_task.status = "SUCCESS"
                fresh_task.error_message = None
                fresh_task.updated_at = utcnow_naive()
                db.commit()
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            # 清理本次失败产生的孤儿对象文件
            for cat, fname in saved_objects:
                storage.delete(cat, fname)

            retryable = _is_retryable_exception(exc) and attempt < max_retries
            if retryable:
                logger.warning(
                    "OCR 任务发生可重试瞬时故障 task_id=%s attempt=%s/%s: %s",
                    task_id,
                    attempt + 1,
                    max_retries,
                    exc,
                )
                # 使用全新独立 Session 回写 PENDING，防止原数据库连接已断开导致二次异常跳过重试
                try:
                    with SessionLocal() as err_db:
                        with pg_worker_bypass_context(err_db):
                            pending_task = err_db.get(OcrTask, task_id)
                            if pending_task is not None and pending_task.status == "PROCESSING":
                                pending_task.status = "PENDING"
                                pending_task.error_message = f"瞬时故障待重试 ({attempt + 1}/{max_retries}): {str(exc)[:300]}"
                                pending_task.updated_at = utcnow_naive()
                                err_db.commit()
                except Exception as write_exc:
                    logger.warning("独立 Session 回写 PENDING 失败，仍向上抛出以触发队列重试 task_id=%s: %s", task_id, write_exc)
                raise RetryableOcrTaskError(str(exc)) from exc

            logger.exception("OCR 任务执行失败（终止态） task_id=%s: %s", task_id, exc)
            try:
                with SessionLocal() as err_db:
                    with pg_worker_bypass_context(err_db):
                        failed_task = err_db.get(OcrTask, task_id)
                        if failed_task is not None and failed_task.status == "PROCESSING":
                            failed_task.status = "FAILED"
                            failed_task.error_message = str(exc)[:1000]
                            failed_task.updated_at = utcnow_naive()
                            err_db.commit()
            except Exception as write_exc:
                logger.warning("独立 Session 回写 FAILED 失败 task_id=%s: %s", task_id, write_exc)


def reclaim_stale_processing_tasks(stale_after_seconds: int = 300, limit: int = 50) -> int:
    """扫描并原子回收长时间卡在 PROCESSING 的僵死任务，重置为 PENDING 后重新入队。"""
    cutoff = utcnow_naive() - timedelta(seconds=max(30, int(stale_after_seconds)))
    now = utcnow_naive()
    reclaimed_ids: list[int] = []

    with SessionLocal() as db:
        with pg_worker_bypass_context(db):
            stale_ids = list(
                db.scalars(
                    select(OcrTask.id)
                    .where(OcrTask.status == "PROCESSING", OcrTask.updated_at < cutoff)
                    .order_by(OcrTask.updated_at.asc())
                    .limit(max(1, min(limit, 200)))
                ).all()
            )
            for tid in stale_ids:
                res = db.execute(
                    update(OcrTask)
                    .where(OcrTask.id == tid, OcrTask.status == "PROCESSING", OcrTask.updated_at < cutoff)
                    .values(
                        status="PENDING",
                        error_message="检测到任务执行超时卡死，已自动回收重入队",
                        updated_at=now,
                    )
                )
                if res.rowcount == 1:
                    reclaimed_ids.append(int(tid))
            if reclaimed_ids:
                db.commit()

    if reclaimed_ids:
        queue = get_task_queue()
        for tid in reclaimed_ids:
            queue.enqueue_ocr_task(tid)
        logger.warning("已回收僵死 PROCESSING 任务并重新入队: count=%s ids=%s", len(reclaimed_ids), reclaimed_ids)
    return len(reclaimed_ids)


class TaskQueue(ABC):
    """异步任务队列统一接口。"""

    @abstractmethod
    def enqueue_ocr_task(self, task_id: int) -> None:
        """异步投递 OCR 任务，立即返回不阻塞 Web 主线程。"""


class LocalThreadQueue(TaskQueue):
    """本地轻量异步线程池队列（Windows 零依赖、不阻塞 FastAPI 事件循环，内置瞬时故障退避重试）。"""

    def __init__(self, max_workers: int = 2, max_retries: int = 2, retry_delay_seconds: float = 1.5):
        self._executor = ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="ocr-worker")
        self._max_retries = max(0, int(max_retries))
        self._retry_delay_seconds = max(0.0, float(retry_delay_seconds))

    def _run_with_retry(self, task_id: int) -> None:
        for attempt in range(self._max_retries + 1):
            try:
                process_ocr_task(task_id, attempt=attempt, max_retries=self._max_retries)
                return
            except RetryableOcrTaskError:
                if attempt >= self._max_retries:
                    return
                delay = self._retry_delay_seconds * (2**attempt)
                if delay > 0:
                    time.sleep(delay)

    def enqueue_ocr_task(self, task_id: int) -> None:
        self._executor.submit(self._run_with_retry, task_id)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False)


def _create_celery_app():
    """构造全局唯一 Celery 应用实例（供 docker-compose worker 容器与生产队列复用）。"""
    from celery import Celery

    settings = get_settings()
    app = Celery(
        "ocr_wrongbook_worker",
        broker=settings.CELERY_BROKER_URL,
        backend=settings.CELERY_RESULT_BACKEND,
    )
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        task_acks_late=True,
        worker_prefetch_multiplier=1,
    )

    @app.task(name="ocr.process_task", bind=True, max_retries=2, default_retry_delay=3)
    def _celery_ocr_task(self, task_id: int) -> dict:
        retries = int(getattr(self.request, "retries", 0) or 0)
        max_r = int(self.max_retries if self.max_retries is not None else 2)
        try:
            process_ocr_task(task_id, attempt=retries, max_retries=max_r)
        except RetryableOcrTaskError as exc:
            countdown = min(30, 3 * (2**retries))
            raise self.retry(exc=exc, countdown=countdown)
        return {"task_id": task_id, "status": "done"}

    return app, _celery_ocr_task


# 供 `celery -A app.infra.task_queue:celery_app worker -l info` 与 CeleryQueue 共同复用单一实例
celery_app, _celery_ocr_task = _create_celery_app()


class CeleryQueue(TaskQueue):
    """生产容器模式 Celery + Redis 异步队列适配器。"""

    def enqueue_ocr_task(self, task_id: int) -> None:
        _celery_ocr_task.delay(task_id)


@lru_cache
def get_task_queue() -> TaskQueue:
    """按配置返回本地线程池队列或 Celery 分布式任务队列。"""
    settings = get_settings()
    if settings.QUEUE_BACKEND == "celery":
        return CeleryQueue()
    return LocalThreadQueue(max_workers=settings.LOCAL_QUEUE_WORKERS)
