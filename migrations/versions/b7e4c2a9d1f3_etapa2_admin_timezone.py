"""Adicionar papel de administrador e fuso horário IANA às localizações

Revision ID: b7e4c2a9d1f3
Revises: 9f4b2c7d1e0a
Create Date: 2026-12-20 22:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b7e4c2a9d1f3'
down_revision = '9f4b2c7d1e0a'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('is_admin', sa.Boolean(), nullable=False, server_default=sa.false())
        )

    with op.batch_alter_table('locations', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                'timezone',
                sa.String(length=64),
                nullable=False,
                server_default='Europe/Lisbon',
            )
        )


def downgrade():
    with op.batch_alter_table('locations', schema=None) as batch_op:
        batch_op.drop_column('timezone')

    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('is_admin')
