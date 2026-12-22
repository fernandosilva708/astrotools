"""add magnitude and size_arcmin to celestial_objects

Revision ID: a1b2c3d4e5f6
Revises: c3d8e1a4b902
Create Date: 2026-12-22 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a1b2c3d4e5f6'
down_revision = 'c3d8e1a4b902'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('celestial_objects', sa.Column('magnitude', sa.Float(), nullable=True))
    op.add_column('celestial_objects', sa.Column('size_arcmin', sa.Float(), nullable=True))


def downgrade():
    op.drop_column('celestial_objects', 'size_arcmin')
    op.drop_column('celestial_objects', 'magnitude')