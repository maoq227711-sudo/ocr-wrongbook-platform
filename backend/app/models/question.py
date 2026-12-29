"""错题核心主表（wrong_questions）与错题-标签关联表（question_tags）ORM 模型。"""

from datetime import datetime, timedelta

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Table, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time_utils import utcnow_naive
from app.infra.database import Base

# 错题与知识点标签多对多关联表
question_tags = Table(
    "question_tags",
    Base.metadata,
    Column("question_id", Integer, ForeignKey("wrong_questions.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("knowledge_tags.id", ondelete="CASCADE"), primary_key=True),
)


class WrongQuestion(Base):
    """结构化错题主表，记录题干、解析、错因、掌握度及艾宾浩斯下次复习时间。"""

    __tablename__ = "wrong_questions"
    __table_args__ = (
        Index("ix_wrong_questions_user_subject", "user_id", "subject"),
        Index("ix_wrong_questions_user_review", "user_id", "next_review_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    task_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("ocr_tasks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    subject: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    question_type: Mapped[str] = mapped_column(String(32), nullable=False, default="single_choice")
    stem_text: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_stem: Mapped[str] = mapped_column(Text, nullable=False, default="")
    answer_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error_reason: Mapped[str] = mapped_column(String(64), nullable=False, default="concept_unclear")
    note_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source_img_url: Mapped[str | None] = mapped_column(String(500), nullable=True, index=True)
    mastery_level: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    wrong_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    review_stage: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_review_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=lambda: utcnow_naive() + timedelta(days=1)
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow_naive)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_naive, onupdate=utcnow_naive
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)

    user = relationship("User", back_populates="wrong_questions")
    tags = relationship("KnowledgeTag", secondary=question_tags, lazy="selectin")
    review_logs = relationship("ReviewLog", back_populates="question", cascade="all, delete-orphan")
