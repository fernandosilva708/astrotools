# SPDX-License-Identifier: GPL-2.0-only
"""merge heads plate_solve_attempts e user avatar

Revision ID: 9f4b2c7d1e0a
Revises: 7fe29cf29ffa, e71a82f34c99
Create Date: 2026-12-20 21:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '9f4b2c7d1e0a'
down_revision = ('7fe29cf29ffa', 'e71a82f34c99')
branch_labels = None
depends_on = None


def upgrade():
    # Migração de convergência dos dois ramos existentes: não altera o esquema.
    pass


def downgrade():
    # Ao reverter o merge, os dois ramos anteriores voltam a ficar como heads.
    pass
