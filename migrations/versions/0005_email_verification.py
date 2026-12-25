"""Email verification and password reset: retailers.email_verified_at, email_codes

Every retailer that exists when this runs is marked verified (at its created_at), so existing accounts keep signing in.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-13 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('retailers', sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True), schema='retailer')
    retailers = sa.table(
        'retailers',
        sa.column('created_at', sa.DateTime(timezone=True)),
        sa.column('email_verified_at', sa.DateTime(timezone=True)),
        schema='retailer',
    )
    op.execute(
        retailers.update()
        .where(retailers.c.email_verified_at.is_(None))
        .values(email_verified_at=sa.func.coalesce(retailers.c.created_at, sa.func.now()))
    )

    op.create_table('email_codes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('retailer_id', sa.Integer(), nullable=False),
    sa.Column('purpose', sa.String(length=16), nullable=False),
    sa.Column('code_hash', sa.String(length=64), nullable=False),
    sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['retailer_id'], ['retailer.retailers.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('retailer_id', 'purpose'),
    schema='retailer'
    )


def downgrade():
    op.drop_table('email_codes', schema='retailer')
    op.drop_column('retailers', 'email_verified_at', schema='retailer')
