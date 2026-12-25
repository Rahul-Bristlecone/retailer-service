"""Notifications: retailers.notifications_cleared_at

The account's cleared marker on the Notifications page (notifications/service.py): Clear All removes the notifications
up to it from the list. NULL means nothing has been cleared, which every retailer that exists when this runs starts
with, so nothing is backfilled.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-10 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'retailers', sa.Column('notifications_cleared_at', sa.DateTime(timezone=True), nullable=True), schema='retailer'
    )


def downgrade():
    op.drop_column('retailers', 'notifications_cleared_at', schema='retailer')
