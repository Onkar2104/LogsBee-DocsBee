"""Record case outcome changes."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB

revision = "0047_case_outcome_history"
down_revision = "0046_case_outcomes"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "case_outcome_history",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("account_id", UUID(as_uuid=True), nullable=False),
        sa.Column("client_id", UUID(as_uuid=True), nullable=False),
        sa.Column("case_id", UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", UUID(as_uuid=True), nullable=False),
        sa.Column("previous", JSONB(), nullable=False),
        sa.Column("current", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id", "client_id", "case_id"],
                                ["client_cases.account_id", "client_cases.client_id", "client_cases.id"],
                                ondelete="RESTRICT", name="fk_outcome_history_case"),
    )
    op.create_index("ix_outcome_history_case", "case_outcome_history", ["account_id", "case_id", "created_at"])


def downgrade():
    op.drop_index("ix_outcome_history_case", table_name="case_outcome_history")
    op.drop_table("case_outcome_history")
