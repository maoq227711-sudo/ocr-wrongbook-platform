"""为 tenants 表补充租户级教师邀请码、公开注册开关与单租户在途 OCR 队列上限字段。

Revision ID: 20261229_0005
Revises: 20261227_0004
Create Date: 2026-12-29 10:55:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261229_0005"
down_revision: Union[str, None] = "20261227_0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """幂等补充 tenants 表多租户治理与配额隔离字段，并确保 default 租户存在。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("tenants")}

    if "max_active_ocr_tasks" not in cols:
        op.add_column(
            "tenants",
            sa.Column("max_active_ocr_tasks", sa.Integer(), nullable=False, server_default="20"),
        )
    if "teacher_invite_code" not in cols:
        op.add_column(
            "tenants",
            sa.Column("teacher_invite_code", sa.String(length=64), nullable=True),
        )
    if "allow_public_register" not in cols:
        op.add_column(
            "tenants",
            sa.Column("allow_public_register", sa.Boolean(), nullable=False, server_default=sa.true()),
        )

    exists = bind.execute(sa.text("SELECT 1 FROM tenants WHERE id = 'default'")).scalar()
    if not exists:
        bind.execute(
            sa.text(
                "INSERT INTO tenants (id, name, max_papers_per_user, daily_ocr_quota, max_active_ocr_tasks, allow_public_register, is_active, created_at) "
                "VALUES ('default', '默认租户', 200, 300, 20, :allow_reg, :active, CURRENT_TIMESTAMP)"
            ),
            {"allow_reg": True, "active": True},
        )


def downgrade() -> None:
    """回滚删除新增列。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("tenants")}
    with op.batch_alter_table("tenants") as batch_op:
        if "allow_public_register" in cols:
            batch_op.drop_column("allow_public_register")
        if "teacher_invite_code" in cols:
            batch_op.drop_column("teacher_invite_code")
        if "max_active_ocr_tasks" in cols:
            batch_op.drop_column("max_active_ocr_tasks")
