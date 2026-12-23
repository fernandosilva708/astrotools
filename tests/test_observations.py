# SPDX-License-Identifier: GPL-2.0-only
from app import db
from app.models import Observation, User


def create_user(app, username, email):
    with app.app_context():
        u = User(username=username, email=email)
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()
        return u.id


def test_observation_add_and_list(client, app):
    """Testa a criação e listagem de observações no diário de bordo."""
    u_id = create_user(app, "observador1", "obs1@example.com")
    client.post("/auth/login", data={"username": "observador1", "password": "pass123"})

    resp = client.post(
        "/observations/add",
        data={
            "target": "M31 Galaxia de Andromeda",
            "notes": "Noite limpa com boa transparencia.",
            "ra": "0.712",
            "dec": "41.269",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Andromeda" in resp.data

    with app.app_context():
        obs = Observation.query.filter_by(user_id=u_id).first()
        assert obs is not None
        assert obs.target == "M31 Galaxia de Andromeda"
        assert obs.ra == 0.712
        assert obs.dec == 41.269


def test_observation_delete_security(client, app):
    """Testa se apenas o autor da observação consegue eliminá-la via POST."""
    u1_id = create_user(app, "autor_obs", "autor@example.com")
    create_user(app, "outro_obs", "outro@example.com")

    with app.app_context():
        obs = Observation(target="Jupiter", notes="Quatro luas galileanas visiveis.", user_id=u1_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    # Iniciar sessão com o utilizador 2 e tentar eliminar a observação do utilizador 1
    client.post("/auth/login", data={"username": "outro_obs", "password": "pass123"})
    resp = client.post(f"/observations/delete/{obs_id}")
    assert resp.status_code == 403

    with app.app_context():
        assert db.session.get(Observation, obs_id) is not None

    # Iniciar sessão com o autor legítimo e eliminar
    client.get("/auth/logout")
    client.post("/auth/login", data={"username": "autor_obs", "password": "pass123"})
    resp = client.post(f"/observations/delete/{obs_id}", follow_redirects=True)
    assert resp.status_code == 200

    with app.app_context():
        assert db.session.get(Observation, obs_id) is None


def test_observation_export_csv(client, app):
    """A exportação CSV devolve apenas as observações do utilizador autenticado."""
    u1_id = create_user(app, "autor_csv", "autor_csv@example.com")
    u2_id = create_user(app, "outro_csv", "outro_csv@example.com")

    with app.app_context():
        obs = Observation(
            target="M42 Névoa de Órion",
            notes="Boa transparencia.",
            ra=5.588,
            dec=-5.391,
            user_id=u1_id,
        )
        db.session.add(obs)
        # Observação de outro utilizador não deve aparecer no CSV
        obs_other = Observation(target="Saturno", notes="Outro utilizador.", user_id=u2_id)
        db.session.add(obs_other)
        db.session.commit()

    client.post("/auth/login", data={"username": "autor_csv", "password": "pass123"})
    resp = client.get("/observations/export.csv")
    assert resp.status_code == 200
    assert resp.mimetype == "text/csv"
    assert "attachment" in resp.headers.get("Content-Disposition", "")

    content = resp.data.decode("utf-8")
    assert "M42" in content
    assert "Saturno" not in content
    assert "5.588" in content


def test_observation_export_csv_requires_login(client, app):
    """Sem sessão, a exportação redirecciona para o início de sessão."""
    resp = client.get("/observations/export.csv", follow_redirects=False)
    assert resp.status_code in (302, 401)
