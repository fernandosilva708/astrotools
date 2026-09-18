# SPDX-License-Identifier: GPL-2.0-only
from app import db
from app.models import GalleryImage, Location, Observation, User


def test_dashboard_requires_login(client):
    """Testa se o acesso ao dashboard exige autenticação prévia."""
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/auth/login" in resp.headers.get("Location", "")


def test_dashboard_authenticated_content(client, app):
    """Testa o carregamento dos resumos de dados e localização no dashboard."""
    with app.app_context():
        u = User(username="dash_user", email="dash@example.com")
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()

        loc = Location(
            name="Observatório Porto",
            latitude=41.1579,
            longitude=-8.6291,
            elevation=83.0,
            user_id=u.id,
        )
        db.session.add(loc)
        db.session.commit()
        u.default_location_id = loc.id

        img = GalleryImage(
            filename="lua.png", title="Lua Crescente", filepath="/tmp/lua.png", user_id=u.id
        )
        obs = Observation(target="Jupiter", user_id=u.id)
        db.session.add_all([img, obs])
        db.session.commit()

    client.post("/auth/login", data={"username": "dash_user", "password": "pass123"})
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Lua Crescente" in resp.data
    assert b"Jupiter" in resp.data
