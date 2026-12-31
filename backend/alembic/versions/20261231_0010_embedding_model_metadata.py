"""为 question_embeddings 表新增 embedding_model 元数据列，支持稠密语义编码器版本追踪与过期向量自动重算。

Revision ID: 20261231_0010
Revises: 20261229_0009
Create Date: 2026-12-31 13:30:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261231_0010"
down_revision: Union[str, None] = "20261229_0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """幂等新增 question_embeddings.embedding_model 字段。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "question_embeddings" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("question_embeddings")}
    if "embedding_model" not in cols:
        op.add_column(
            "question_embeddings",
            sa.Column(
                "embedding_model",
                sa.String(length=128),
                nullable=False,
                server_default="hash-blake2b-256",
            ),
        )


def downgrade() -> None:
    """回滚移除 question_embeddings.embedding_model 字段。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "question_embeddings" not in set(inspector.get_table_names()):
        return
    cols = {c["name"] for c in inspector.get_columns("question_embeddings")}
    if "embedding_model" in cols:
        with op.batch_alter_table("question_embeddings") as batch_op:
            batch_op.drop_column("embedding_model")
