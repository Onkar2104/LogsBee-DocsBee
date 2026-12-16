"""Add organization-level consent for external AI processing."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0041_account_ai_preferences"
down_revision = "0040_formatting_jobs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "account_ai_preferences",
        sa.Column("account_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("external_processing_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_by", UUID(as_uuid=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("account_ai_preferences")
