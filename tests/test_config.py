# SPDX-License-Identifier: GPL-2.0-only
"""Testes de validação dos ambientes de configuração e segurança."""

import pytest
from cryptography.fernet import Fernet

from app import create_app


def test_development_config():
    """Testa se a configuração de desenvolvimento ativa debug e host local."""
    app = create_app("development")
    assert app.config["DEBUG"] is True
    assert app.config["TESTING"] is False


def test_testing_config():
    """Testa se a configuração de testes utiliza base de dados em memória e desativa CSRF."""
    app = create_app("testing")
    assert app.config["TESTING"] is True
    assert app.config["WTF_CSRF_ENABLED"] is False
    assert app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"


def test_production_config_rejects_insecure_key(monkeypatch):
    """Garante que o ambiente de produção recusa arrancar com chaves secretas inseguras."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", "chave-secreta-padrao-desenvolvimento")

    with pytest.raises(ValueError, match="ERRO DE SEGURANÇA"):
        create_app("production")


def test_production_config_accepts_secure_key(monkeypatch):
    """Garante que o ambiente de produção arranca com SECRET_KEY e FERNET_KEY válidas."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", "uma-chave-verdadeiramente-longa-e-segura-1234567890")
    monkeypatch.setenv("FERNET_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)

    app = create_app("production")
    assert app.config["DEBUG"] is False
    assert app.config["TESTING"] is False
    assert app.config["SECRET_KEY"] == "uma-chave-verdadeiramente-longa-e-segura-1234567890"
    assert app.config["SESSION_COOKIE_SECURE"] is True
