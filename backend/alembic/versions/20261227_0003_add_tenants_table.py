"""新增独立 tenants 租户实体表并回填历史 users.tenant_id，建立多租户实体外键基础。

Revision ID: 20261227_0003
Revises: 20261224_0002
Create Date: 2026-12-27 02:55:00
"""

from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261227_0003"
down_revision: Union[str, None] = "20261224_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """幂等创建 tenants 表、回填存量租户并在 PostgreSQL 补齐外键约束。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "tenants" not in tables:
        op.create_table(
            "tenants",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column("name", sa.String(length=128), nullable=False, server_default="默认租户"),
            sa.Column("max_papers_per_user", sa.Integer(), nullable=False, server_default="200"),
            sa.Column("daily_ocr_quota", sa.Integer(), nullable=False, server_default="300"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False, default=datetime.utcnow),
        )

    # 先将存量 users.tenant_id 原地规范化（去空格/转小写/空值回落 default），防止加外键时因脏数据失败
    bind.execute(
        sa.text(
            "UPDATE users SET tenant_id = "
            "CASE WHEN TRIM(COALESCE(tenant_id, '')) = '' THEN 'default' ELSE LOWER(TRIM(tenant_id)) END"
        )
    )

    # 回填 default 及存量 users.tenant_id，避免添加外键时出现孤儿引用
    existing_ids = {row[0] for row in bind.execute(sa.text("SELECT id FROM tenants")).fetchall()}
    user_tids = {
        (row[0] or "default").strip().lower() or "default"
        for row in bind.execute(sa.text("SELECT DISTINCT tenant_id FROM users")).fetchall()
    }
    user_tids.add("default")
    now = datetime.utcnow()
    for tid in sorted(user_tids - existing_ids):
        bind.execute(
            sa.text(
                "INSERT INTO tenants (id, name, max_papers_per_user, daily_ocr_quota, is_active, created_at) "
                "VALUES (:id, :name, 200, 300, :active, :created_at)"
            ),
            {
                "id": tid,
                "name": "默认租户" if tid == "default" else f"租户 {tid}",
                "active": True,
                "created_at": now,
            },
        )

    # PostgreSQL 环境显式补充外键约束（SQLite 旧表由新表结构与 ORM 钩子保障）
    if bind.dialect.name == "postgresql":
        fks = inspector.get_foreign_keys("users")
        has_fk = any(
            fk.get("referred_table") == "tenants" and "tenant_id" in (fk.get("constrained_columns") or [])
            for fk in fks
        )
        if not has_fk:
            op.create_foreign_key(
                "fk_users_tenant_id_tenants",
                "users",
                "tenants",
                ["tenant_id"],
                ["id"],
                ondelete="RESTRICT",
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if bind.dialect.name == "postgresql":
        fks = inspector.get_foreign_keys("users")
        if any(fk.get("name") == "fk_users_tenant_id_tenants" for fk in fks):
            op.drop_constraint("fk_users_tenant_id_tenants", "users", type_="foreignkey")
    if "tenants" in set(inspector.get_table_names()):
        op.drop_table("tenants")
