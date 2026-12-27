"""为 wrong_questions.source_img_url 补充数据库索引，消除删题/换图引用计数全表扫描。

Revision ID: 20261227_0004
Revises: 20261227_0003
Create Date: 2026-12-27 12:35:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261227_0004"
down_revision: Union[str, None] = "20261227_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEX_NAME = "ix_wrong_questions_source_img_url"


def upgrade() -> None:
    """幂等创建 wrong_questions.source_img_url 索引。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = {idx.get("name") for idx in inspector.get_indexes("wrong_questions")}
    if _INDEX_NAME not in existing:
        op.create_index(_INDEX_NAME, "wrong_questions", ["source_img_url"], unique=False)


def downgrade() -> None:
    """回滚删除索引。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = {idx.get("name") for idx in inspector.get_indexes("wrong_questions")}
    if _INDEX_NAME in existing:
        op.drop_index(_INDEX_NAME, table_name="wrong_questions")
