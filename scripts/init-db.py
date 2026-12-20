#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Script de inicialização segura da base de dados SQLite do AstroTools.

Requer que as migrações Alembic tenham sido aplicadas previamente
(``flask db upgrade``) e pode carregar o catálogo base e criar o
administrador inicial a partir de variáveis de ambiente explícitas.
"""

import argparse
import os
import sys
from pathlib import Path

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

# Adiciona o directório raiz do projecto ao sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Importações da aplicação após ajustar o sys.path
from app import create_app, db  # noqa: E402

MIGRATIONS_DIR = PROJECT_ROOT / "migrations"


def validate_migrated_schema(engine=None, migrations_dir=None):
    """Verifica se ``alembic_version`` existe e coincide com os heads do Alembic.

    Devolve um par ``(ok, mensagem_erro)``. Uma base de dados sem migrações
    aplicadas ou com revisões pendentes é rejeitada.
    """
    target_engine = engine or db.engine
    inspector = inspect(target_engine)
    if not inspector.has_table("alembic_version"):
        return (
            False,
            "A base de dados não foi migrada. Execute primeiro: flask db upgrade",
        )

    script = ScriptDirectory(str(migrations_dir or MIGRATIONS_DIR))
    heads = set(script.get_heads())
    with target_engine.connect() as connection:
        current = set(MigrationContext.configure(connection).get_current_heads())

    if current != heads:
        current_str = ", ".join(sorted(current)) or "nenhuma"
        heads_str = ", ".join(sorted(heads)) or "nenhum"
        return (
            False,
            "A base de dados não está na revisão mais recente "
            f"(atual: {current_str}; heads: {heads_str}). "
            "Execute primeiro: flask db upgrade",
        )
    return True, ""


def init_database(seed_data=False, create_admin=False, update_admin=False):
    """Verifica o esquema migrado e carrega dados base de forma explícita."""
    print("🔭 [AstroTools] A preparar dados da base de dados SQLite...")
    app = create_app()

    with app.app_context():
        schema_ok, error_message = validate_migrated_schema()
        if not schema_ok:
            print(f"❌ {error_message}", file=sys.stderr)
            return False

        env_admin = bool(os.getenv("ADMIN_USERNAME") or os.getenv("ADMIN_PASSWORD"))
        if update_admin and not (create_admin or env_admin):
            print(
                "❌ --update-admin requer --create-admin ou "
                "ADMIN_USERNAME/ADMIN_PASSWORD definidos.",
                file=sys.stderr,
            )
            return False

        if seed_data or create_admin or env_admin:
            from seed_db import create_admin_from_env, seed_catalog, seed_locations

            if seed_data:
                print("🌱 A carregar catálogo de objetos celestes...")
                seed_catalog()

            if create_admin or env_admin:
                user = create_admin_from_env(required=create_admin, allow_update=update_admin)
                if user is not None:
                    seed_locations(user)

    print("🚀 Base de dados pronta para utilização.")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Inicializador da base de dados AstroTools")
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Popula o catálogo base de objetos celestes (sem credenciais)",
    )
    parser.add_argument(
        "--create-admin",
        action="store_true",
        help=(
            "Cria o administrador usando ADMIN_USERNAME, ADMIN_PASSWORD e "
            "ADMIN_EMAIL (obrigatório definir as duas primeiras; para atualizar "
            "um administrador existente use também --update-admin)"
        ),
    )
    parser.add_argument(
        "--update-admin",
        action="store_true",
        help=(
            "Permite atualizar um administrador já existente com o mesmo username "
            "(requer --create-admin ou ADMIN_USERNAME/ADMIN_PASSWORD)"
        ),
    )
    args = parser.parse_args()

    try:
        ok = init_database(
            seed_data=args.seed,
            create_admin=args.create_admin,
            update_admin=args.update_admin,
        )
    except Exception as exc:
        print(f"❌ Erro ao preparar a base de dados: {exc}", file=sys.stderr)
        sys.exit(1)
    sys.exit(0 if ok else 1)
