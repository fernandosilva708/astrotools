# SPDX-License-Identifier: GPL-2.0-only
"""Testes do endpoint /health.json (monitorização local e administradores)."""

from app import db
from app.models import User


def test_health_json_loopback_sem_autenticacao(client):
    """O healthcheck local consulta /health.json sem sessão."""
    response = client.get("/health.json", environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert response.status_code == 200
    payload = response.get_json()
    assert "generated_at" in payload
    assert payload["verdict"]["level"] in {"green", "yellow", "red"}
    assert "disk" in payload and "database" in payload
    assert "kernel" in payload and "tle" in payload
    assert "jobs" in payload and "backup" in payload


def test_health_json_fora_de_loopback_exige_admin(client, app):
    """Fora de loopback, utilizadores anónimos ou normais recebem 403."""
    response = client.get("/health.json", environ_base={"REMOTE_ADDR": "192.168.1.50"})
    assert response.status_code == 403

    with app.app_context():
        user = User(username="utilizador", email="u@example.com")
        user.set_password("Password123!")
        db.session.add(user)
        db.session.commit()

    client.post(
        "/auth/login",
        data={"username": "utilizador", "password": "Password123!"},
        environ_base={"REMOTE_ADDR": "192.168.1.50"},
    )
    response = client.get("/health.json", environ_base={"REMOTE_ADDR": "192.168.1.50"})
    assert response.status_code == 403


def test_health_json_admin_fora_de_loopback(client, app):
    """Administrador autenticado pode consultar /health.json remotamente."""
    with app.app_context():
        admin = User(username="admin", email="admin@example.com", is_admin=True)
        admin.set_password("Password123!")
        db.session.add(admin)
        db.session.commit()

    client.post(
        "/auth/login",
        data={"username": "admin", "password": "Password123!"},
        environ_base={"REMOTE_ADDR": "192.168.1.50"},
    )
    response = client.get("/health.json", environ_base={"REMOTE_ADDR": "192.168.1.50"})
    assert response.status_code == 200
