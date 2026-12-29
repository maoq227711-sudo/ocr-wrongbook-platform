"""原始试卷记录表（exam_papers）ORM 模型。"""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time_utils import utcnow_naive
from app.infra.database import Base


class ExamPaper(Base):
    """用户上传的原始试卷（支持单张图片及多页 PDF 自动拆页）。"""

    __tablename__ = "exam_papers"
    __table_args__ = (Index("ix_exam_papers_user_created", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    subject: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    file_url: Mapped[str] = mapped_column(String(500), nullable=False)
    file_type: Mapped[str] = mapped_column(String(16), nullable=False, default="image")
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    pages_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="READY")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)

    user = relationship("User", back_populates="papers")
    ocr_tasks = relationship("OcrTask", back_populates="paper", cascade="all, delete-orphan")
