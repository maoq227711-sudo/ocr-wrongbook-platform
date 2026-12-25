"""初始数据表迁移：创建系统全部 7 张核心业务表。

Revision ID: 20261218_0001
Revises:
Create Date: 2026-12-18 10:50:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261218_0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. users 用户与角色表
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("role", sa.String(length=16), nullable=False, server_default="student"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
    )
    op.create_index("ix_users_username", "users", ["username"], unique=True)

    # 2. exam_papers 原始试卷表
    op.create_table(
        "exam_papers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("subject", sa.String(length=64), nullable=False),
        sa.Column("file_url", sa.String(length=500), nullable=False),
        sa.Column("file_type", sa.String(length=16), nullable=False, server_default="image"),
        sa.Column("page_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("pages_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="READY"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_exam_papers_user_id", "exam_papers", ["user_id"], unique=False)
    op.create_index("ix_exam_papers_subject", "exam_papers", ["subject"], unique=False)
    op.create_index("ix_exam_papers_user_created", "exam_papers", ["user_id", "created_at"], unique=False)

    # 3. ocr_tasks OCR 异步识别任务表
    op.create_table(
        "ocr_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("paper_id", sa.Integer(), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("crop_box_json", sa.JSON(), nullable=False),
        sa.Column("preprocess_options_json", sa.JSON(), nullable=False),
        sa.Column("formula_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cropped_img_url", sa.String(length=500), nullable=True),
        sa.Column("preprocessed_img_url", sa.String(length=500), nullable=True),
        sa.Column("raw_ocr_json", sa.JSON(), nullable=True),
        sa.Column("avg_confidence", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="PENDING"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("preprocess_ms", sa.Integer(), nullable=True),
        sa.Column("ocr_ms", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["paper_id"], ["exam_papers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ocr_tasks_user_id", "ocr_tasks", ["user_id"], unique=False)
    op.create_index("ix_ocr_tasks_paper_id", "ocr_tasks", ["paper_id"], unique=False)
    op.create_index("ix_ocr_tasks_status", "ocr_tasks", ["status"], unique=False)

    # 4. knowledge_tags 树形知识点标签表
    op.create_table(
        "knowledge_tags",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("subject", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["parent_id"], ["knowledge_tags.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("subject", "name", "parent_id", name="uq_tag_subject_name_parent"),
    )
    op.create_index("ix_knowledge_tags_subject", "knowledge_tags", ["subject"], unique=False)
    op.create_index("ix_knowledge_tags_parent_id", "knowledge_tags", ["parent_id"], unique=False)

    # 5. wrong_questions 错题核心主表
    op.create_table(
        "wrong_questions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("subject", sa.String(length=64), nullable=False),
        sa.Column("question_type", sa.String(length=32), nullable=False, server_default="single_choice"),
        sa.Column("stem_text", sa.Text(), nullable=False),
        sa.Column("normalized_stem", sa.Text(), nullable=False, server_default=""),
        sa.Column("answer_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("error_reason", sa.String(length=64), nullable=False, server_default="concept_unclear"),
        sa.Column("note_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_img_url", sa.String(length=500), nullable=True),
        sa.Column("mastery_level", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("wrong_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("review_stage", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_review_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["ocr_tasks.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_wrong_questions_user_id", "wrong_questions", ["user_id"], unique=False)
    op.create_index("ix_wrong_questions_task_id", "wrong_questions", ["task_id"], unique=False)
    op.create_index("ix_wrong_questions_subject", "wrong_questions", ["subject"], unique=False)
    op.create_index("ix_wrong_questions_user_subject", "wrong_questions", ["user_id", "subject"], unique=False)
    op.create_index("ix_wrong_questions_user_review", "wrong_questions", ["user_id", "next_review_at"], unique=False)

    # 6. question_tags 错题-标签关联表
    op.create_table(
        "question_tags",
        sa.Column("question_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["question_id"], ["wrong_questions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tag_id"], ["knowledge_tags.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("question_id", "tag_id"),
    )

    # 7. review_logs 复习打卡记录表
    op.create_table(
        "review_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("question_id", sa.Integer(), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("review_stage", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reviewed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["question_id"], ["wrong_questions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_review_logs_user_id", "review_logs", ["user_id"], unique=False)
    op.create_index("ix_review_logs_question_id", "review_logs", ["question_id"], unique=False)
    op.create_index("ix_review_logs_user_reviewed", "review_logs", ["user_id", "reviewed_at"], unique=False)


def downgrade() -> None:
    op.drop_table("review_logs")
    op.drop_table("question_tags")
    op.drop_table("wrong_questions")
    op.drop_table("knowledge_tags")
    op.drop_table("ocr_tasks")
    op.drop_table("exam_papers")
    op.drop_table("users")
