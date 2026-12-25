# SPDX-License-Identifier: GPL-2.0-only
import os

# Define ambiente de testes ANTES de importar a aplicação
# (config.py avalia os.getenv no momento da definição de classe)
os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret")

import pytest

from app import create_app
from app import db as _db


@pytest.fixture
def app():
    # Salva variáveis de ambiente originais
    orig_db_url = os.environ.get("DATABASE_URL")
    orig_secret = os.environ.get("SECRET_KEY")
    orig_env = os.environ.get("APP_ENV")

    from app.security import rate_limiter

    rate_limiter.reset()
    app = create_app("testing")
    with app.app_context():
        _db.create_all()
        yield app

        # Drena o pool global de solve automático ANTES de tocar na base de
        # dados: testes que disparam rotas de upload/ingest sem parchar
        # schedule_auto_solve enfileiram tarefas reais (solve_pipeline_background)
        # cujos workers "autosolve" fecham ligações sqlite em corrida com o
        # teardown — causa do SIGSEGV intermitente (exit 139 em do_close) nos
        # runners Ubuntu. Esperar as tarefas com a base ainda viva elimina a
        # corrida; o reset evita que o teste seguinte submeta para um pool já
        # desligado (RuntimeError). As tarefas falham depressa em CI (sem
        # ASTAP e sem chave da API), pelo que o drain não bloqueia.
        from app.astrometry import solver as _solver_module

        _executor = _solver_module._solve_executor
        _solver_module._solve_executor = None
        if _executor is not None:
            _executor.shutdown(wait=True)

        _db.session.remove()

        # No SQLite, desativa as chaves forasteiras na ligação direta antes de
        # eliminar as tabelas (o listener de ligação ativa-as por omissão).
        # A limpeza é best-effort: a base em memória desaparece com a ligação,
        # por isso um falha no DROP não pode rebentar o teardown (flake de CI
        # com cursores finalizados pelo GC durante a limpeza).
        try:
            raw_conn = _db.engine.raw_connection()
            try:
                cursor = raw_conn.cursor()
                cursor.execute("PRAGMA foreign_keys=OFF")
                cursor.close()
            finally:
                raw_conn.close()
            _db.drop_all()
        except Exception:  # pragma: no cover - limpeza best-effort
            pass
        finally:
            # Garante que nenhuma ligação sobrevive ao teste (evita fugas de
            # conexões entre fixtures e warnings de GC no meio do teardown).
            _db.engine.dispose()

    # Restaura ambiente original
    if orig_db_url is not None:
        os.environ["DATABASE_URL"] = orig_db_url
    else:
        os.environ.pop("DATABASE_URL", None)

    if orig_secret is not None:
        os.environ["SECRET_KEY"] = orig_secret
    else:
        os.environ.pop("SECRET_KEY", None)

    if orig_env is not None:
        os.environ["APP_ENV"] = orig_env
    else:
        os.environ.pop("APP_ENV", None)


@pytest.fixture
def client(app):
    return app.test_client()
