# SPDX-License-Identifier: GPL-2.0-only
"""Renomeia a tabela ``app_configs`` para ``system_settings``.

Centralização da configuração global numa única tabela com nome canónico
(dívida técnica do planeamento). O ``RENAME TABLE`` do SQLite preserva os
dados existentes — nenhuma chave é perdida.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "e5f6a7b8c9d0"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade():
    # Só renomeia se a tabela antiga existir (instalações já actualizadas
    # ou bases novas criadas directamente pelo modelo ficam intactas).
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("app_configs"):
        op.rename_table("app_configs", "system_settings")


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("system_settings"):
        op.rename_table("system_settings", "app_configs")