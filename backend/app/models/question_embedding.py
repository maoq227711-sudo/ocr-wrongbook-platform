"""错题持久化向量索引表（question_embeddings）ORM 模型：PostgreSQL 支持 pgvector HNSW，SQLite 无缝降级 JSON 向量。"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.time_utils import utcnow_naive
from app.infra.database import Base

EMBEDDING_DIM = 256
DEFAULT_HASH_EMBEDDING_MODEL = "hash-blake2b-256"


class QuestionEmbedding(Base):
    """持久化错题语义向量表，替代单进程内存全表重训，支持多实例共享与万级错题检索。"""

    __tablename__ = "question_embeddings"
    __table_args__ = (
        Index("ix_question_embeddings_user_subject", "user_id", "subject"),
    )

    question_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("wrong_questions.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    subject: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dim: Mapped[int] = mapped_column(Integer, nullable=False, default=EMBEDDING_DIM)
    embedding_model: Mapped[str] = mapped_column(
        String(128), nullable=False, default=DEFAULT_HASH_EMBEDDING_MODEL, server_default=DEFAULT_HASH_EMBEDDING_MODEL
    )
    embedding_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow_naive, onupdate=utcnow_naive
    )

    def get_vector(self) -> list[float]:
        """解析持久化向量数组。"""
        try:
            data = json.loads(self.embedding_json or "[]")
            return [float(x) for x in data] if isinstance(data, list) else []
        except Exception:
            return []

    def set_vector(self, vec: list[float]) -> None:
        """序列化保存向量并同步维度。"""
        self.dim = len(vec)
        self.embedding_json = json.dumps([round(float(x), 6) for x in vec], separators=(",", ":"))
