"""Add case outcome metadata without changing lifecycle status."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0046_case_outcomes"
down_revision = "0045_template_cleanup_processing"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("client_cases", sa.Column("outcome", sa.String(30), nullable=False, server_default="pending"))
    op.add_column("client_cases", sa.Column("outcome_date", sa.Date(), nullable=True))
    op.add_column("client_cases", sa.Column("outcome_remarks", sa.Text(), nullable=True))
    op.add_column("client_cases", sa.Column("outcome_updated_by", UUID(as_uuid=True), nullable=True))
    op.add_column("client_cases", sa.Column("outcome_updated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("ck_cases_outcome", "client_cases", "outcome IN ('pending','won','lost','partial','settled','withdrawn','dismissed')")
    op.create_check_constraint("ck_cases_outcome_date", "client_cases", "(outcome = 'pending' AND outcome_date IS NULL) OR (outcome != 'pending' AND outcome_date IS NOT NULL)")
    op.create_index("ix_cases_account_outcome", "client_cases", ["account_id", "outcome"])


def downgrade():
    op.drop_index("ix_cases_account_outcome", table_name="client_cases")
    op.drop_constraint("ck_cases_outcome_date", "client_cases", type_="check")
    op.drop_constraint("ck_cases_outcome", "client_cases", type_="check")
    for name in ("outcome_updated_at", "outcome_updated_by", "outcome_remarks", "outcome_date", "outcome"):
        op.drop_column("client_cases", name)
