"""Business logo: retailers.logo, retailers.logo_content_type

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-12 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('retailers', sa.Column('logo', sa.LargeBinary(), nullable=True), schema='retailer')
    op.add_column('retailers', sa.Column('logo_content_type', sa.String(length=20), nullable=True), schema='retailer')


def downgrade():
    op.drop_column('retailers', 'logo_content_type', schema='retailer')
    op.drop_column('retailers', 'logo', schema='retailer')
