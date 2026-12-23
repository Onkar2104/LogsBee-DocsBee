"""Preserve percentage adjustment calculation inputs."""
from alembic import op
import sqlalchemy as sa

revision = "0049_fee_adjustment_percentage"
down_revision = "0048_expense_categories"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("payment_adjustments", sa.Column("percentage_value", sa.Numeric(14, 2), nullable=True))
    op.add_column("payment_adjustments", sa.Column("percentage_base", sa.Numeric(14, 2), nullable=True))

def downgrade():
    op.drop_column("payment_adjustments", "percentage_base")
    op.drop_column("payment_adjustments", "percentage_value")
