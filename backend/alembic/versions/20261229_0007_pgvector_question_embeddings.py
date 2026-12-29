"""新增错题持久化向量表 question_embeddings（PostgreSQL 自动启用 pgvector 扩展与 HNSW 索引）。

Revision ID: 20261229_0007
Revises: 20261229_0006
Create Date: 2026-12-29 11:20:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261229_0007"
down_revision: Union[str, None] = "20261229_0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """创建 question_embeddings 表；若当前为 PostgreSQL 则启用 pgvector 扩展并构建 HNSW 余弦索引。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "question_embeddings" not in tables:
        op.create_table(
            "question_embeddings",
            sa.Column(
                "question_id",
                sa.Integer(),
                sa.ForeignKey("wrong_questions.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("subject", sa.String(length=64), nullable=False),
            sa.Column("dim", sa.Integer(), nullable=False, server_default="256"),
            sa.Column("embedding_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )
        op.create_index("ix_question_embeddings_user_id", "question_embeddings", ["user_id"])
        op.create_index("ix_question_embeddings_subject", "question_embeddings", ["subject"])
        op.create_index("ix_question_embeddings_user_subject", "question_embeddings", ["user_id", "subject"])

    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
        cols = {c["name"] for c in inspector.get_columns("question_embeddings")}
        if "embedding_vec" not in cols:
            bind.execute(sa.text("ALTER TABLE question_embeddings ADD COLUMN embedding_vec vector(256)"))
        bind.execute(
            sa.text(
                "CREATE INDEX IF NOT EXISTS ix_question_embeddings_hnsw_cosine "
                "ON question_embeddings USING hnsw (embedding_vec vector_cosine_ops)"
            )
        )


def downgrade() -> None:
    """回滚删除 question_embeddings 表。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "question_embeddings" in set(inspector.get_table_names()):
        op.drop_table("question_embeddings")
