"""Notifications: retailers.notifications_read_at

The account's read marker on the Notifications page (notifications/service.py): the notifications after it are unread.
NULL means since the account was created, so a new account starts with nothing unread. Every retailer that exists when
this runs gets the migration's time, so the invoices and rejections from before don't all show as unread when the
feature arrives.

The notifications themselves aren't stored here: they are read from the supplier tables (supplier migration 0037 adds
orders.rejected_at, which this service reads, so it must run before this service of the same release starts).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-07 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'retailers', sa.Column('notifications_read_at', sa.DateTime(timezone=True), nullable=True), schema='retailer'
    )
    retailers = sa.table(
        'retailers', sa.column('notifications_read_at', sa.DateTime(timezone=True)), schema='retailer'
    )
    op.execute(retailers.update().values(notifications_read_at=sa.func.now()))


def downgrade():
    op.drop_column('retailers', 'notifications_read_at', schema='retailer')
