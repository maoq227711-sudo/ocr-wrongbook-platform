"""知识点标签字典表（knowledge_tags）ORM 模型（支持树形章节结构与严格级联删除）。"""

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infra.database import Base


class KnowledgeTag(Base):
    """按学科组织的树形知识点标签。"""

    __tablename__ = "knowledge_tags"
    __table_args__ = (UniqueConstraint("subject", "name", "parent_id", name="uq_tag_subject_name_parent"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    subject: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("knowledge_tags.id", ondelete="CASCADE"), nullable=True, index=True
    )

    parent = relationship("KnowledgeTag", remote_side="KnowledgeTag.id", back_populates="children")
    children = relationship(
        "KnowledgeTag",
        back_populates="parent",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
