"""Add recoverable template deletion metadata."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0043_template_trash"
down_revision = "0042_remove_account_ai_prefs"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("legal_templates", "legal_template_versions"):
        op.add_column(table, sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column("deleted_by", postgresql.UUID(as_uuid=True), nullable=True))


def downgrade():
    for table in ("legal_template_versions", "legal_templates"):
        op.drop_column(table, "deleted_by")
        op.drop_column(table, "deleted_at")
