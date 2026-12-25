"""6-digit connection codes: connection_code_failures

Supplier connection codes are 6 digits now (supplier migration 0032), which can be guessed. Each row counts the codes
one retailer sent that no supplier issued, since window_started_at; connections/service.py refuses the retailer's codes
for the rest of the window after CONNECTION_CODE_MAX_FAILURES of them. Rows are deleted with the account.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('connection_code_failures',
    sa.Column('retailer_id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('failures', sa.Integer(), nullable=False),
    sa.Column('window_started_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['retailer_id'], ['retailer.retailers.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('retailer_id'),
    schema='retailer'
    )


def downgrade():
    op.drop_table('connection_code_failures', schema='retailer')
