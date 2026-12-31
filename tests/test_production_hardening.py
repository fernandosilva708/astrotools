# SPDX-License-Identifier: GPL-2.0-only
"""Guardas de endurecimento de produção (cookie Secure e FERNET_KEY obrigatória)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from flask import Flask

from config import ProductionConfig, is_valid_fernet_key

ROOT = Path(__file__).resolve().parent.parent
SECRET_TESTE = "a" * 48


@pytest.fixture
def production_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = SECRET_TESTE
    return app


def test_is_valid_fernet_key():
    assert is_valid_fernet_key(Fernet.generate_key().decode())
    assert not is_valid_fernet_key(None)
    assert not is_valid_fernet_key("")
    assert not is_valid_fernet_key("chave-arbitraria")


def test_production_cookie_secure_por_defeito(monkeypatch, production_app):
    """Em produção o cookie de sessão é Secure por defeito."""
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("FERNET_KEY", Fernet.generate_key().decode())
    ProductionConfig.init_app(production_app)
    assert production_app.config["SESSION_COOKIE_SECURE"] is True


def test_production_cookie_secure_opt_out_explicito(monkeypatch, production_app):
    """SESSION_COOKIE_SECURE=0 permite explicitamente HTTP em LAN local."""
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "0")
    monkeypatch.setenv("FERNET_KEY", Fernet.generate_key().decode())
    ProductionConfig.init_app(production_app)
    assert production_app.config["SESSION_COOKIE_SECURE"] is False


def test_production_exige_fernet_key(monkeypatch, production_app):
    """Sem FERNET_KEY válida, a arranque em produção falha rapidamente."""
    monkeypatch.delenv("FERNET_KEY", raising=False)
    monkeypatch.delenv("ALLOW_FERNET_FALLBACK", raising=False)
    with pytest.raises(ValueError, match="FERNET_KEY"):
        ProductionConfig.init_app(production_app)

    monkeypatch.setenv("FERNET_KEY", "invalida")
    with pytest.raises(ValueError, match="FERNET_KEY"):
        ProductionConfig.init_app(production_app)


def test_production_fallback_legado_explicito(monkeypatch, production_app):
    """ALLOW_FERNET_FALLBACK=1 documenta a migração sem bloquear o arranque."""
    monkeypatch.delenv("FERNET_KEY", raising=False)
    monkeypatch.setenv("ALLOW_FERNET_FALLBACK", "1")
    ProductionConfig.init_app(production_app)
    assert production_app.config["SESSION_COOKIE_SECURE"] is True


def test_models_em_producao_sem_fernet_falha_isoladamente():
    """Importar app.models em produção sem FERNET_KEY falha (sem depender de create_app)."""
    env = os.environ.copy()
    env.update(
        {
            "APP_ENV": "production",
            "SECRET_KEY": SECRET_TESTE,
            "DATABASE_URL": "sqlite:///:memory:",
        }
    )
    env.pop("FERNET_KEY", None)
    env.pop("ALLOW_FERNET_FALLBACK", None)
    proc = subprocess.run(
        [sys.executable, "-c", "import app.models"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode != 0
    assert "FERNET_KEY" in proc.stderr
