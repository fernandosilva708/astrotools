# SPDX-License-Identifier: GPL-2.0-only
"""Testes do decorador ``admin_required`` (app/decorators.py).

Todas as rotas da aplicação empilham ``@login_required`` sobre
``@admin_required``, pelo que o 401 para anónimos só é alcançável com o
decorador aplicado diretamente — cenário testado aqui com uma app Flask
mínima e independente.
"""

from flask import Flask

from app.decorators import admin_required


def _make_app():
    app = Flask(__name__)

    @app.route("/segredo")
    @admin_required
    def segredo():
        return "segredo"

    return app


def test_admin_required_anonimo_devolve_401():
    """Sem sessão, o decorador aborta com 401 (antes de qualquer 403)."""
    from unittest.mock import patch

    class _Anonimo:
        """Utilizador anónimo (só o necessário pelo decorador)."""

        is_authenticated = False

    with patch("app.decorators.current_user", _Anonimo()):
        resp = _make_app().test_client().get("/segredo")
    assert resp.status_code == 401


def test_admin_required_utilizador_normal_devolve_403():
    """Autenticado mas sem privilégios de admin recebe 403."""
    from unittest.mock import patch

    class _NormalUser:
        """Utilizador autenticado sem privilégios (só o necessário pelo decorador)."""

        is_authenticated = True
        is_admin = False

    with patch("app.decorators.current_user", _NormalUser()):
        resp = _make_app().test_client().get("/segredo")
    assert resp.status_code == 403


def test_admin_required_admin_accede():
    """Autenticado com privilégios de admin chega à view."""
    from unittest.mock import patch

    class _AdminUser:
        """Utilizador autenticado com privilégios de admin."""

        is_authenticated = True
        is_admin = True

    with patch("app.decorators.current_user", _AdminUser()):
        resp = _make_app().test_client().get("/segredo")
    assert resp.status_code == 200
    assert resp.data == b"segredo"
