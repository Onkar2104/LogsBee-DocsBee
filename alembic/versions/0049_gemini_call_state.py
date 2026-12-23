"""Store shared Gemini cooldowns and expiring case template analysis leases."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0049_gemini_call_state"
down_revision = "0048_expense_categories"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "gemini_call_state",
        sa.Column("scope", sa.String(80), primary_key=True),
        sa.Column("target", sa.String(80), primary_key=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("blocked_until", sa.DateTime(timezone=True)),
        sa.Column("classification", sa.String(20)),
        sa.Column("retry_known", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("lease_token", UUID(as_uuid=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
    )


def downgrade():
    op.drop_table("gemini_call_state")
