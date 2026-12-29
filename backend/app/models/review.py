"""复习打卡日志表（review_logs）ORM 模型。"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time_utils import utcnow_naive
from app.infra.database import Base


class ReviewLog(Base):
    """错题复习打卡记录，用于驱动遗忘曲线统计与 30 天学情趋势看板。"""

    __tablename__ = "review_logs"
    __table_args__ = (Index("ix_review_logs_user_reviewed", "user_id", "reviewed_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    question_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("wrong_questions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    result: Mapped[str] = mapped_column(String(16), nullable=False)  # pass | fail
    review_stage: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)

    user = relationship("User", back_populates="review_logs")
    question = relationship("WrongQuestion", back_populates="review_logs")
