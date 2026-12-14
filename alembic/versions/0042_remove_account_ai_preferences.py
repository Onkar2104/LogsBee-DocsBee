"""Remove organization-level AI preferences; AI is available to authorized users."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0042_remove_account_ai_prefs"
down_revision = "0041_account_ai_preferences"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_table("account_ai_preferences")


def downgrade():
    op.create_table(
        "account_ai_preferences",
        sa.Column("account_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("external_processing_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_by", UUID(as_uuid=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
