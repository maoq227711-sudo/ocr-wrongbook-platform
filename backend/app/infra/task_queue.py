"""双模式异步任务队列抽象层：本地线程池队列（LocalThreadQueue）+ 生产 Celery 适配器（CeleryQueue）。"""

import logging
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache

from app.core.config import get_settings
from app.core.tenant import pg_worker_bypass_context
from app.core.time_utils import utcnow_naive
from app.infra.database import SessionLocal
from app.infra.storage import StorageBackend, get_storage
from app.models.ocr_task import OcrTask
from app.models.paper import ExamPaper
from app.services.ocr_pipeline import run_ocr_on_bytes

logger = logging.getLogger(__name__)


def process_ocr_task(task_id: int) -> None:
    """核心 OCR Worker 任务执行函数：独立事务驱动 PENDING -> PROCESSING -> SUCCESS / FAILED，带异常回滚与孤儿文件清理。"""
    saved_objects: list[tuple[str, str]] = []
    storage = get_storage()

    with SessionLocal() as db:
        with pg_worker_bypass_context(db):
            task = db.get(OcrTask, task_id)
            if task is None:
                logger.warning("OCR 任务不存在，跳过执行: task_id=%s", task_id)
                return

            # 切换到处理中状态
            task.status = "PROCESSING"
            task.error_message = None
            task.updated_at = utcnow_naive()
            db.commit()

        try:
            with pg_worker_bypass_context(db):
                paper = db.get(ExamPaper, task.paper_id)
                if paper is None:
                    raise ValueError(f"关联试卷不存在: paper_id={task.paper_id}")
                pages = paper.pages_json or []
                page_no = task.page_no
                crop_box_json = task.crop_box_json
                preprocess_options_json = task.preprocess_options_json
                formula_enabled = task.formula_enabled

            page_entry = next((p for p in pages if int(p.get("page_no", 1)) == page_no), None)
            if page_entry is None:
                raise ValueError(f"试卷第 {page_no} 页图片不存在")

            parsed = StorageBackend.parse_api_url(page_entry.get("img_url"))
            if parsed is None:
                raise ValueError("试卷页面存储路径无效")

            page_bytes = storage.read_bytes(parsed[0], parsed[1])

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
            logger.exception("OCR 任务执行失败 task_id=%s: %s", task_id, exc)
            db.rollback()
            # 清理本次失败产生的孤儿对象文件
            for cat, fname in saved_objects:
                storage.delete(cat, fname)
            with pg_worker_bypass_context(db):
                failed_task = db.get(OcrTask, task_id)
                if failed_task is not None:
                    failed_task.status = "FAILED"
                    failed_task.error_message = str(exc)[:1000]
                    failed_task.updated_at = utcnow_naive()
                    db.commit()


class TaskQueue(ABC):
    """异步任务队列统一接口。"""

    @abstractmethod
    def enqueue_ocr_task(self, task_id: int) -> None:
        """异步投递 OCR 任务，立即返回不阻塞 Web 主线程。"""


class LocalThreadQueue(TaskQueue):
    """本地轻量异步线程池队列（Windows 零依赖、不阻塞 FastAPI 事件循环）。"""

    def __init__(self, max_workers: int = 2):
        self._executor = ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="ocr-worker")

    def enqueue_ocr_task(self, task_id: int) -> None:
        self._executor.submit(process_ocr_task, task_id)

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
        process_ocr_task(task_id)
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
    """根据环境变量配置返回异步队列单例。"""
    settings = get_settings()
    if settings.QUEUE_BACKEND == "celery":
        return CeleryQueue()
    return LocalThreadQueue(max_workers=settings.LOCAL_QUEUE_WORKERS)
