"""OCR 异步识别任务表（ocr_tasks）ORM 模型。"""

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time_utils import utcnow_naive
from app.infra.database import Base


class OcrTask(Base):
    """切题异步识别任务记录，承载状态机流转、逐行置信度与分阶段耗时数据。"""

    __tablename__ = "ocr_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    paper_id: Mapped[int] = mapped_column(Integer, ForeignKey("exam_papers.id", ondelete="CASCADE"), nullable=False, index=True)
    page_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    crop_box_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    preprocess_options_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    formula_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cropped_img_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    preprocessed_img_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    raw_ocr_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    avg_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING", index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    preprocess_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ocr_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_naive, onupdate=utcnow_naive
    )

    paper = relationship("ExamPaper", back_populates="ocr_tasks")
