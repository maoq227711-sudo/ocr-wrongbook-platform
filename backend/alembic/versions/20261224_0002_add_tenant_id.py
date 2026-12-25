"""为 users 表新增多租户逻辑隔离字段 tenant_id。

Revision ID: 20261224_0002
Revises: 20261218_0001
Create Date: 2026-12-24 18:35:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261224_0002"
down_revision: Union[str, None] = "20261218_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """幂等增加 tenant_id 字段与索引，无缝兼容既有 SQLite / PostgreSQL 数据库。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("users")}
    if "tenant_id" not in cols:
        op.add_column(
            "users",
            sa.Column("tenant_id", sa.String(length=64), nullable=False, server_default="default"),
        )
        op.create_index("ix_users_tenant_id", "users", ["tenant_id"], unique=False)


def downgrade() -> None:
    """回滚移除 tenant_id 字段。"""
    op.drop_index("ix_users_tenant_id", table_name="users")
    op.drop_column("users", "tenant_id")
