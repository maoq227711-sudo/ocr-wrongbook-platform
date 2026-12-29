"""新增 audit_logs 审计表、users.is_active、knowledge_tags.tenant_id 与 wrong_questions.deleted_at。

Revision ID: 20261229_0006
Revises: 20261229_0005
Create Date: 2026-12-29 11:10:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261229_0006"
down_revision: Union[str, None] = "20261229_0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """幂等升级运营治理、标签租户隔离与软删除回收站结构。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # 1. audit_logs 审计日志表
    if "audit_logs" not in tables:
        op.create_table(
            "audit_logs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("actor_user_id", sa.Integer(), nullable=True),
            sa.Column("actor_username", sa.String(length=64), nullable=False, server_default="system"),
            sa.Column("actor_role", sa.String(length=16), nullable=False, server_default="system"),
            sa.Column("tenant_id", sa.String(length=64), nullable=False, server_default="default"),
            sa.Column("action", sa.String(length=64), nullable=False),
            sa.Column("resource_type", sa.String(length=64), nullable=False),
            sa.Column("resource_id", sa.String(length=128), nullable=False, server_default=""),
            sa.Column("detail_json", sa.JSON(), nullable=False),
            sa.Column("ip_address", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("request_id", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )
        op.create_index("ix_audit_logs_actor_user_id", "audit_logs", ["actor_user_id"])
        op.create_index("ix_audit_logs_tenant_id", "audit_logs", ["tenant_id"])
        op.create_index("ix_audit_logs_action", "audit_logs", ["action"])
        op.create_index("ix_audit_logs_request_id", "audit_logs", ["request_id"])
        op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])
        op.create_index("ix_audit_logs_tenant_created", "audit_logs", ["tenant_id", "created_at"])
        op.create_index("ix_audit_logs_action_created", "audit_logs", ["action", "created_at"])

    # 2. users.is_active
    user_cols = {c["name"] for c in inspector.get_columns("users")}
    if "is_active" not in user_cols:
        op.add_column("users", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))

    # 3. knowledge_tags.tenant_id（NULL 表示平台只读模板）
    tag_cols = {c["name"] for c in inspector.get_columns("knowledge_tags")}
    if "tenant_id" not in tag_cols:
        existing_uqs = {uq.get("name") for uq in inspector.get_unique_constraints("knowledge_tags")}
        with op.batch_alter_table("knowledge_tags") as batch_op:
            batch_op.add_column(sa.Column("tenant_id", sa.String(length=64), nullable=True))
            batch_op.create_index("ix_knowledge_tags_tenant_id", ["tenant_id"])
            batch_op.create_foreign_key(
                "fk_knowledge_tags_tenant_id",
                "tenants",
                ["tenant_id"],
                ["id"],
                ondelete="CASCADE",
            )
            if "uq_tag_subject_name_parent" in existing_uqs:
                batch_op.drop_constraint("uq_tag_subject_name_parent", type_="unique")
            batch_op.create_unique_constraint(
                "uq_tag_tenant_subject_name_parent",
                ["tenant_id", "subject", "name", "parent_id"],
            )

    # 4. wrong_questions.deleted_at（软删除回收站）
    q_cols = {c["name"] for c in inspector.get_columns("wrong_questions")}
    if "deleted_at" not in q_cols:
        op.add_column("wrong_questions", sa.Column("deleted_at", sa.DateTime(), nullable=True))
        op.create_index("ix_wrong_questions_deleted_at", "wrong_questions", ["deleted_at"])


def downgrade() -> None:
    """回滚 P1 结构变更。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    q_cols = {c["name"] for c in inspector.get_columns("wrong_questions")}
    if "deleted_at" in q_cols:
        with op.batch_alter_table("wrong_questions") as batch_op:
            batch_op.drop_index("ix_wrong_questions_deleted_at")
            batch_op.drop_column("deleted_at")

    tag_cols = {c["name"] for c in inspector.get_columns("knowledge_tags")}
    if "tenant_id" in tag_cols:
        with op.batch_alter_table("knowledge_tags") as batch_op:
            batch_op.drop_index("ix_knowledge_tags_tenant_id")
            batch_op.drop_column("tenant_id")

    user_cols = {c["name"] for c in inspector.get_columns("users")}
    if "is_active" in user_cols:
        with op.batch_alter_table("users") as batch_op:
            batch_op.drop_column("is_active")

    if "audit_logs" in tables:
        op.drop_table("audit_logs")
