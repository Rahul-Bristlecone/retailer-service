"""Delivery locations: retailer_locations, order_deliveries

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-04 15:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('retailer_locations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('retailer_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('location_type', sa.String(length=20), nullable=False),
    sa.Column('phone', sa.String(length=20), nullable=False),
    sa.Column('address', sa.String(length=500), nullable=False),
    sa.Column('city', sa.String(length=100), nullable=False),
    sa.Column('state', sa.String(length=100), nullable=False),
    sa.Column('country', sa.String(length=100), nullable=False),
    sa.Column('postal_code', sa.String(length=10), nullable=False),
    sa.Column('is_default', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['retailer_id'], ['retailer.retailers.id'], ),
    sa.PrimaryKeyConstraint('id'),
    schema='retailer'
    )
    op.create_index(op.f('ix_retailer_retailer_locations_retailer_id'), 'retailer_locations', ['retailer_id'], unique=False, schema='retailer')
    # Written by hand: autogenerate skips expression and partial indexes.
    op.create_index('ux_retailer_locations_name_lower', 'retailer_locations', ['retailer_id', sa.text('lower(name)')], unique=True, schema='retailer')
    op.create_index('ux_retailer_locations_default', 'retailer_locations', ['retailer_id'], unique=True, schema='retailer', postgresql_where=sa.text('is_default'))
    op.create_table('order_deliveries',
    sa.Column('order_id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('retailer_id', sa.Integer(), nullable=False),
    sa.Column('location_id', sa.Integer(), nullable=True),
    sa.Column('location_type', sa.String(length=20), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('phone', sa.String(length=20), nullable=False),
    sa.Column('address', sa.String(length=500), nullable=False),
    sa.Column('city', sa.String(length=100), nullable=False),
    sa.Column('state', sa.String(length=100), nullable=False),
    sa.Column('country', sa.String(length=100), nullable=False),
    sa.Column('postal_code', sa.String(length=10), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['location_id'], ['retailer.retailer_locations.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['retailer_id'], ['retailer.retailers.id'], ),
    sa.PrimaryKeyConstraint('order_id'),
    schema='retailer'
    )
    op.create_index(op.f('ix_retailer_order_deliveries_location_id'), 'order_deliveries', ['location_id'], unique=False, schema='retailer')
    op.create_index(op.f('ix_retailer_order_deliveries_retailer_id'), 'order_deliveries', ['retailer_id'], unique=False, schema='retailer')


def downgrade():
    op.drop_index(op.f('ix_retailer_order_deliveries_retailer_id'), table_name='order_deliveries', schema='retailer')
    op.drop_index(op.f('ix_retailer_order_deliveries_location_id'), table_name='order_deliveries', schema='retailer')
    op.drop_table('order_deliveries', schema='retailer')
    op.drop_index('ux_retailer_locations_default', table_name='retailer_locations', schema='retailer')
    op.drop_index('ux_retailer_locations_name_lower', table_name='retailer_locations', schema='retailer')
    op.drop_index(op.f('ix_retailer_retailer_locations_retailer_id'), table_name='retailer_locations', schema='retailer')
    op.drop_table('retailer_locations', schema='retailer')
