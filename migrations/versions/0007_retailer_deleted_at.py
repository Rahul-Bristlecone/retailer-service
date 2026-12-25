"""Delete My Data: retailers.deleted_at

When the retailer deleted the account; NULL for a live one. Every retailer that exists when this runs keeps NULL.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-23 14:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('retailers', sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True), schema='retailer')


def downgrade():
    op.drop_column('retailers', 'deleted_at', schema='retailer')
