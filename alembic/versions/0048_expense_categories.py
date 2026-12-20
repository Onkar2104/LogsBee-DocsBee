"""Organization-specific expense categories."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0048_expense_categories"
down_revision = "0047_case_outcome_history"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("expense_categories",
        sa.Column("account_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("normalized_name", sa.String(300), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False))

def downgrade():
    op.drop_table("expense_categories")
