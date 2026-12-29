"""知识点标签字典表（knowledge_tags）ORM 模型（支持树形章节结构与严格级联删除）。"""

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.infra.database import Base


class KnowledgeTag(Base):
    """按学科与租户组织的树形知识点标签：tenant_id=None 表示平台级只读模板，非空表示租户自定义标签。"""

    __tablename__ = "knowledge_tags"
    __table_args__ = (
        UniqueConstraint("tenant_id", "subject", "name", "parent_id", name="uq_tag_tenant_subject_name_parent"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True, index=True
    )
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
