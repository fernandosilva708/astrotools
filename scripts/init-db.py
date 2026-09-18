#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Script de inicialização segura da base de dados SQLite do AstroTools.

Cria as tabelas necessárias e aplica migrações sem apagar nem corromper dados existentes.
Pode opcionalmente popular os dados de catálogo astronómico e localizações com a opção --seed.
"""

import argparse
import sys
from pathlib import Path

# Adiciona o directório raiz do projecto ao sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app, db  # noqa: E402


def init_database(seed_data=False):
    """Inicializa a base de dados de forma segura."""
    print("🔭 [AstroTools] A inicializar a base de dados SQLite...")
    app = create_app()

    with app.app_context():
        # Cria as tabelas caso ainda não existam
        db.create_all()
        print("✅ Tabelas da base de dados verificadas/criadas com sucesso.")

        if seed_data:
            print("🌱 A carregar catálogo de dados base e localizações...")
            from seed_db import seed

            seed()
            print("✅ Dados base carregados com sucesso.")

    print("🚀 Base de dados pronta para utilização.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Inicializador da base de dados AstroTools")
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Popula a base de dados com catálogo astronómico e dados iniciais",
    )
    args = parser.parse_args()

    init_database(seed_data=args.seed)
