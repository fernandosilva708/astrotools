# SPDX-License-Identifier: GPL-2.0-only
"""Testes do frontend e proxy do Telescopius (R1-2)."""

from types import SimpleNamespace
from unittest.mock import patch

from app import db
from app.models import User

# IP público de exemplo (evita resolução DNS em testes) e alvo privado para SSRF.
PUBLIC_IP = "https://93.184.216.34"
PRIVATE_URL = "http://127.0.0.1:5000"


def _create_user(app, username, *, telescopius_url=None, password="password123"):
    """Helper para criar um utilizador com URL do Telescopius opcional."""
    with app.app_context():
        user = User(username=username, email=f"{username}@example.com")
        user.set_password(password)
        if telescopius_url is not None:
            user.telescopius_base_url = telescopius_url
        db.session.add(user)
        db.session.commit()
        return user.id


def _login(client, username):
    client.post("/auth/login", data={"username": username, "password": "password123"})


def test_index_requires_login(client):
    """Anónimo é redireccionado para o login."""
    assert client.get("/telescopius/").status_code == 302


def test_index_page_renders_form_and_base_url(client, app):
    """A página mostra o formulário, o JS dedicado e a URL base do utilizador."""
    _create_user(app, "tel_ui", telescopius_url=PUBLIC_IP)
    _login(client, "tel_ui")

    resp = client.get("/telescopius/")
    assert resp.status_code == 200
    assert b"telescopius-form" in resp.data
    assert b"telescopius.js" in resp.data
    assert b"telescopius-path" in resp.data
    assert PUBLIC_IP.encode() in resp.data
    # O título do separador é traduzível (title_key → data-i18n no <title>).
    assert b'data-i18n="page_title_telescopius"' in resp.data


def test_proxy_uses_user_base_url(client, app):
    """O proxy encaminha para a URL base personalizada do utilizador."""
    _create_user(app, "tel_user", telescopius_url=PUBLIC_IP)
    _login(client, "tel_user")

    fake_resp = SimpleNamespace(
        content=b"ok", status_code=200, headers={"content-type": "text/plain"}
    )
    with patch("app.telescopius.routes.safe_get", return_value=fake_resp) as mock_get:
        resp = client.get("/telescopius/proxy?path=/targets/M31")
    assert resp.status_code == 200
    called_url = mock_get.call_args[0][0]
    assert called_url == f"{PUBLIC_IP}/targets/M31"


def test_proxy_does_not_forward_remote_cookies(client, app):
    """Set-Cookie do serviço remoto não é reencaminhado ao browser.

    Um cookie "session" do Telescopius seria aplicado ao domínio AstroTools
    e podia sobrescrever o cookie de sessão local, desligando o utilizador.
    """
    _create_user(app, "tel_cookie", telescopius_url=PUBLIC_IP)
    _login(client, "tel_cookie")

    fake_resp = SimpleNamespace(
        content=b"ok",
        status_code=200,
        headers={
            "content-type": "text/plain",
            "set-cookie": "session=remoto; Path=/",
        },
    )
    with patch("app.telescopius.routes.safe_get", return_value=fake_resp):
        resp = client.get("/telescopius/proxy?path=/M31")
    assert resp.status_code == 200
    assert resp.headers.getlist("Set-Cookie") == []
    # Headers legítimos continuam a ser reencaminhados.
    assert resp.headers.get("content-type") == "text/plain"


def test_proxy_falls_back_to_global_config(client, app):
    """Sem URL do utilizador, usa a configuração global (runtime)."""
    _create_user(app, "tel_global", telescopius_url=None)
    with app.app_context():
        user = User.query.filter_by(username="tel_global").first()
        assert user is not None
        user.telescopius_base_url = None
        db.session.commit()
    _login(client, "tel_global")

    fake_resp = SimpleNamespace(
        content=b"ok", status_code=200, headers={"content-type": "text/plain"}
    )
    with (
        patch("app.telescopius.routes.get_runtime_config", return_value=PUBLIC_IP),
        patch("app.telescopius.routes.safe_get", return_value=fake_resp) as mock_get,
    ):
        resp = client.get("/telescopius/proxy?path=about")
    assert resp.status_code == 200
    # Caminho sem "/" inicial é normalizado pelo proxy.
    assert mock_get.call_args[0][0] == f"{PUBLIC_IP}/about"


def test_proxy_blocks_private_base_url(client, app):
    """URL base privada (loopback) é bloqueada com 502."""
    _create_user(app, "tel_ssrf", telescopius_url=PRIVATE_URL)
    _login(client, "tel_ssrf")

    resp = client.get("/telescopius/proxy?path=/")
    assert resp.status_code == 502
