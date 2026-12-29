"""为 users 表新增 oidc_sub 与租户级唯一索引，阻断 OIDC 回调撞名接管存量账号与跨租户劫持。

Revision ID: 20261229_0009
Revises: 20261229_0008
Create Date: 2026-12-29 11:32:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261229_0009"
down_revision: Union[str, None] = "20261229_0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """幂等向 users 表补充 oidc_sub 列及 (tenant_id, oidc_sub) 唯一索引。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("users")}
    if "oidc_sub" not in cols:
        op.add_column("users", sa.Column("oidc_sub", sa.String(length=128), nullable=True))
    existing_idx = {idx.get("name") for idx in inspector.get_indexes("users")}
    if "ix_users_oidc_sub" not in existing_idx:
        op.create_index("ix_users_oidc_sub", "users", ["oidc_sub"], unique=False)
    if "uq_users_tenant_oidc_sub" not in existing_idx:
        op.create_index("uq_users_tenant_oidc_sub", "users", ["tenant_id", "oidc_sub"], unique=True)


def downgrade() -> None:
    """回滚移除 oidc_sub 列与索引。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_idx = {idx.get("name") for idx in inspector.get_indexes("users")}
    if "uq_users_tenant_oidc_sub" in existing_idx:
        op.drop_index("uq_users_tenant_oidc_sub", table_name="users")
    if "ix_users_oidc_sub" in existing_idx:
        op.drop_index("ix_users_oidc_sub", table_name="users")
    cols = {c["name"] for c in inspector.get_columns("users")}
    if "oidc_sub" in cols:
        with op.batch_alter_table("users") as batch_op:
            batch_op.drop_column("oidc_sub")
