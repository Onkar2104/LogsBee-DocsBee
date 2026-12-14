"""Track Drive deletion intent and receipts, and preserve deleted version numbers."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0045_template_cleanup_processing"
down_revision = "0044_template_drive_queue"
branch_labels = None
depends_on = None

QUEUE = "template_drive_cleanup_queue"


def upgrade():
    op.add_column("legal_templates", sa.Column(
        "deleted_version_numbers", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'")))
    op.add_column(QUEUE, sa.Column("purge_template", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column(QUEUE, sa.Column("started_at", sa.DateTime(timezone=True)))
    op.add_column(QUEUE, sa.Column("remote_deleted_at", sa.DateTime(timezone=True)))
    op.add_column(QUEUE, sa.Column("drive_account_email", sa.String(320)))
    op.create_unique_constraint("uq_template_cleanup_version", QUEUE, ["version_id"])
    op.create_foreign_key("fk_template_cleanup_template", QUEUE, "legal_templates",
                          ["template_id"], ["id"], ondelete="RESTRICT")
    op.create_foreign_key("fk_template_cleanup_version", QUEUE, "legal_template_versions",
                          ["version_id"], ["id"], ondelete="RESTRICT")
    op.create_index("ix_template_cleanup_template", QUEUE, ["template_id", "purge_template"])
    op.create_index("ix_template_trash_age", "legal_templates", ["deleted_at", "id"],
                    postgresql_where=sa.text("deleted_at IS NOT NULL"))
    op.create_index("ix_template_version_trash_age", "legal_template_versions", ["deleted_at", "id"],
                    postgresql_where=sa.text("deleted_at IS NOT NULL"))


def downgrade():
    op.drop_index("ix_template_version_trash_age", table_name="legal_template_versions")
    op.drop_index("ix_template_trash_age", table_name="legal_templates")
    op.drop_index("ix_template_cleanup_template", table_name=QUEUE)
    op.drop_constraint("fk_template_cleanup_version", QUEUE, type_="foreignkey")
    op.drop_constraint("fk_template_cleanup_template", QUEUE, type_="foreignkey")
    op.drop_constraint("uq_template_cleanup_version", QUEUE, type_="unique")
    for column in ("drive_account_email", "remote_deleted_at", "started_at", "purge_template"):
        op.drop_column(QUEUE, column)
    op.drop_column("legal_templates", "deleted_version_numbers")
