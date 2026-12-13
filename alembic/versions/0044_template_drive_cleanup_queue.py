"""Durable template Drive cleanup queue.

Revision ID: 0044_template_drive_cleanup_queue
Revises: 0043_template_trash
"""
from alembic import op
import sqlalchemy as sa

revision = "0044_template_drive_cleanup_queue"
down_revision = "0043_template_trash"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "template_drive_cleanup_queue",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("template_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("file_id", sa.String(255), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_error_code", sa.String(80), nullable=True),
        sa.UniqueConstraint("file_id", name="uq_template_cleanup_file"),
        sa.CheckConstraint("status IN ('pending','processing','completed','blocked')", name="ck_template_cleanup_status"),
        sa.CheckConstraint("attempts >= 0", name="ck_template_cleanup_attempts"),
    )
    op.create_index("ix_template_cleanup_due", "template_drive_cleanup_queue", ["status", "next_attempt_at"])


def downgrade():
    op.drop_index("ix_template_cleanup_due", table_name="template_drive_cleanup_queue")
    op.drop_table("template_drive_cleanup_queue")
