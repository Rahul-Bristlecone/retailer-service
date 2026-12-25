"""Refresh tokens: refresh_tokens

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-05 10:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('refresh_tokens',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('retailer_id', sa.Integer(), nullable=False),
    sa.Column('session_id', sa.String(length=32), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['retailer_id'], ['retailer.retailers.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('token_hash'),
    schema='retailer'
    )
    op.create_index(op.f('ix_retailer_refresh_tokens_retailer_id'), 'refresh_tokens', ['retailer_id'], unique=False, schema='retailer')
    op.create_index(op.f('ix_retailer_refresh_tokens_session_id'), 'refresh_tokens', ['session_id'], unique=False, schema='retailer')


def downgrade():
    op.drop_index(op.f('ix_retailer_refresh_tokens_session_id'), table_name='refresh_tokens', schema='retailer')
    op.drop_index(op.f('ix_retailer_refresh_tokens_retailer_id'), table_name='refresh_tokens', schema='retailer')
    op.drop_table('refresh_tokens', schema='retailer')
