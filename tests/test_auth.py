# SPDX-License-Identifier: GPL-2.0-only
from app import db
from app.models import User


def test_register_success(client, app):
    """Testa o registo bem-sucedido de um novo utilizador."""
    response = client.post(
        "/auth/register",
        data={
            "username": "astronomo_novo",
            "email": "astronomo@example.com",
            "password": "segredo_forte_123",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with app.app_context():
        user = User.query.filter_by(username="astronomo_novo").first()
        assert user is not None
        assert user.check_password("segredo_forte_123")


def test_register_validation_errors(client, app):
    """Testa validações de registo: campos em falta, email inválido e duplicados."""
    # 1. Campos vazios
    resp = client.post(
        "/auth/register", data={"username": "", "email": "", "password": ""}, follow_redirects=True
    )
    assert b"Todos os campos" in resp.data

    # 2. Email inválido
    resp = client.post(
        "/auth/register",
        data={"username": "user1", "email": "email_invalido", "password": "AstroSegura123"},
        follow_redirects=True,
    )
    assert b"invalido" in resp.data or b"inv\xc3\xa1lido" in resp.data

    # 3. Criar utilizador base
    with app.app_context():
        u = User(username="existente", email="existente@example.com")
        u.set_password("AstroSegura123")
        db.session.add(u)
        db.session.commit()

    # 4. Username duplicado
    resp = client.post(
        "/auth/register",
        data={"username": "existente", "email": "outro@example.com", "password": "AstroSegura123"},
        follow_redirects=True,
    )
    assert b"em uso" in resp.data

    # 5. Email duplicado
    resp = client.post(
        "/auth/register",
        data={"username": "outro", "email": "existente@example.com", "password": "AstroSegura123"},
        follow_redirects=True,
    )
    assert b"registado" in resp.data or b"registrado" in resp.data


def test_login_and_logout(client, app):
    """Testa login com credenciais certas, erradas e logout."""
    with app.app_context():
        u = User(username="observador", email="obs@example.com")
        u.set_password("ceu_estrelado")
        db.session.add(u)
        db.session.commit()

    # Login com palavra-passe incorreta
    resp = client.post(
        "/auth/login", data={"username": "observador", "password": "errada"}, follow_redirects=True
    )
    assert b"invalidos" in resp.data or b"inv\xc3\xa1lidos" in resp.data

    # Login com sucesso
    resp = client.post(
        "/auth/login",
        data={"username": "observador", "password": "ceu_estrelado"},
        follow_redirects=True,
    )
    assert resp.status_code == 200

    # Logout
    resp = client.get("/auth/logout", follow_redirects=True)
    assert resp.status_code == 200
    assert "login" in resp.request.path or b"Iniciar" in resp.data
