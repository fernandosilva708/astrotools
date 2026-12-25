# SPDX-License-Identifier: GPL-2.0-only
"""Testes de validação dos manipuladores semânticos de erro HTTP (403, 404 e 500)."""

from app import db
from app.models import User


def test_403_html_error_page(client, app):
    """Um não-admin que acede a uma rota admin recebe a página 403 traduzível."""
    with app.app_context():
        user = User(username="nao_admin", email="nao_admin@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
    client.post("/auth/login", data={"username": "nao_admin", "password": "password123"})

    resp = client.get("/config/catalog")
    assert resp.status_code == 403
    body = resp.get_data(as_text=True)
    assert "403" in body
    assert "Acesso Negado" in body
    # O título e a mensagem são traduzíveis (data-i18n no template 403).
    assert 'data-i18n="error_403_title"' in body
    assert 'data-i18n="error_403_message"' in body


def test_403_json_error(app):
    """Pedidos de API que abortam 403 devolvem JSON com error_key traduzível."""

    @app.route("/api/proibido")
    def _proibido_api():
        from flask import abort

        abort(403)

    client = app.test_client()
    resp = client.get("/api/proibido", headers={"Accept": "application/json"})
    assert resp.status_code == 403
    payload = resp.get_json()
    assert payload is not None
    assert payload["code"] == 403
    assert payload["error_key"] == "error_403_denied"


def test_404_html_error_page(client):
    """Testa a renderização do template 404 em pedidos de navegação web normal."""
    response = client.get("/pagina-que-seguramente-nao-existe-12345")
    assert response.status_code == 404
    assert "404" in response.get_data(as_text=True)
    assert "Objecto Celeste Não Encontrado" in response.get_data(as_text=True)


def test_404_json_error(client):
    """Testa a resposta JSON do 404 quando o pedido é explicitamente de API."""
    response = client.get("/api/recurso-inexistente", headers={"Accept": "application/json"})
    assert response.status_code == 404
    json_data = response.get_json()
    assert json_data is not None
    assert json_data.get("code") == 404
