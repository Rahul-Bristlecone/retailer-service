"""Start existing verified accounts at rollout. Pending registrations start on verification."""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = depends_on = None


def upgrade():
    schema = "retailer" if op.get_context().dialect.name == "postgresql" else None
    op.add_column("retailers", sa.Column("billing_started_at", sa.DateTime(timezone=True)), schema=schema)
    accounts = sa.table("retailers", sa.column("billing_started_at"), sa.column("email_verified_at"), schema=schema)
    op.execute(accounts.update().where(accounts.c.email_verified_at.is_not(None)).values(billing_started_at=sa.func.now()))


def downgrade():
    schema = "retailer" if op.get_context().dialect.name == "postgresql" else None
    op.drop_column("retailers", "billing_started_at", schema=schema)
