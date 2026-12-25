"""Privacy policy consent: retailers.privacy_policy_version, privacy_policy_accepted_at, marketing_opt_in

Registering now requires accepting the GodaamPe Privacy Policy. Every retailer that exists when this runs keeps NULL
for the version and when it was accepted, and false for marketing_opt_in.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-23 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('retailers', sa.Column('privacy_policy_version', sa.String(length=32), nullable=True), schema='retailer')
    op.add_column('retailers', sa.Column('privacy_policy_accepted_at', sa.DateTime(timezone=True), nullable=True), schema='retailer')
    op.add_column('retailers', sa.Column('marketing_opt_in', sa.Boolean(), server_default=sa.false(), nullable=False), schema='retailer')


def downgrade():
    op.drop_column('retailers', 'marketing_opt_in', schema='retailer')
    op.drop_column('retailers', 'privacy_policy_accepted_at', schema='retailer')
    op.drop_column('retailers', 'privacy_policy_version', schema='retailer')
