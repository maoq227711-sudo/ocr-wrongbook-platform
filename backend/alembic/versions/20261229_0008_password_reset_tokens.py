"""新增一次性密码重置令牌表 password_reset_tokens。

Revision ID: 20261229_0008
Revises: 20261229_0007
Create Date: 2026-12-29 11:25:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261229_0008"
down_revision: Union[str, None] = "20261229_0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """幂等创建 password_reset_tokens 表。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "password_reset_tokens" not in set(inspector.get_table_names()):
        op.create_table(
            "password_reset_tokens",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("used_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )
        op.create_index("ix_password_reset_tokens_user_id", "password_reset_tokens", ["user_id"])
        op.create_index("ix_password_reset_tokens_token_hash", "password_reset_tokens", ["token_hash"], unique=True)
        op.create_index("ix_password_reset_tokens_expires_at", "password_reset_tokens", ["expires_at"])


def downgrade() -> None:
    """回滚删除 password_reset_tokens 表。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "password_reset_tokens" in set(inspector.get_table_names()):
        op.drop_table("password_reset_tokens")
