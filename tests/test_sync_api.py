# SPDX-License-Identifier: GPL-2.0-only
"""Testes da API JSON de sincronização móvel /api/sync."""

from datetime import UTC, datetime, timedelta

from app import db
from app.models import GalleryImage, Observation, User


def _make_user(username="syncuser", password="pass123", email=None):
    user = User(
        username=username,
        email=email or f"{username}@example.com",
        password_hash="",
    )
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, username="syncuser", password="pass123"):
    resp = client.post("/api/sync/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    return resp.get_json()["token"], {"Authorization": f"Bearer {resp.get_json()['token']}"}


def test_sync_login_rejeita_credenciais_invalidas(client):
    _make_user()
    resp = client.post("/api/sync/login", json={"username": "syncuser", "password": "errada"})
    assert resp.status_code == 401
    assert resp.get_json()["error_key"] == "sync_invalid_credentials"
    resp = client.post("/api/sync/login", json={"username": "syncuser"})
    assert resp.status_code == 400


def test_sync_login_devolve_token_e_guarda_apenas_hash(client):
    user = _make_user()
    token, _ = _login(client)
    from app.models import SyncToken

    records = SyncToken.query.filter_by(user_id=user.id).all()
    assert len(records) == 1
    assert records[0].token_hash != token
    assert len(records[0].token_hash) == 64


def test_sync_endpoints_exigem_bearer_token(client):
    assert client.get("/api/sync/pull").status_code == 401
    assert client.post("/api/sync/push", json={}).status_code == 401
    assert client.get("/api/sync/pull", headers={"Authorization": "Bearer invalido"}).status_code == 401


def test_sync_push_e_pull_observacoes_e_imagens(client):
    user = _make_user()
    _, headers = _login(client)
    resp = client.post(
        "/api/sync/push",
        headers=headers,
        json={
            "observations": [
                {
                    "id": 1,
                    "target": "M42",
                    "notes": "Noite clara",
                    "observed_at": "2026-12-28T23:30:00Z",
                    "ra": 83.82,
                    "dec": -5.39,
                }
            ],
            "gallery_images": [
                {
                    "id": 1,
                    "filename": "m42.fits",
                    "title": "M42",
                    "description": "Orion",
                    "filepath": "android://m42.fits",
                    "plate_solved": True,
                    "ra": 83.82,
                    "dec": -5.39,
                    "backup_status": False,
                }
            ],
        },
    )
    assert resp.status_code == 200
    assert resp.get_json()["counts"] == {"observations": 1, "gallery_images": 1}

    pull = client.get("/api/sync/pull", headers=headers)
    assert pull.status_code == 200
    payload = pull.get_json()
    assert payload["server_time"]
    assert len(payload["observations"]) == 1
    assert payload["observations"][0]["target"] == "M42"
    assert payload["observations"][0]["updated_at"]
    assert len(payload["gallery_images"]) == 1
    assert payload["gallery_images"][0]["filename"] == "m42.fits"
    assert payload["gallery_images"][0]["plate_solved"] is True


def test_sync_pull_respeita_since_e_isolamento_por_utilizador(client):
    user_a = _make_user("alice", "pass123")
    user_b = _make_user("bob", "pass456")
    token_a, headers_a = _login(client, "alice", "pass123")
    _, headers_b = _login(client, "bob", "pass456")

    obs = Observation(target="M31", notes="", user_id=user_a.id)
    obs.observed_at = datetime.now(UTC)
    db.session.add(obs)
    db.session.commit()

    first = client.get("/api/sync/pull", headers=headers_a).get_json()
    assert len(first["observations"]) == 1
    since = first["server_time"]

    later = (datetime.fromisoformat(since) + timedelta(seconds=2)).isoformat()
    assert client.get("/api/sync/pull", query_string={"since": later}, headers=headers_a).status_code == 200
    assert client.get("/api/sync/pull", query_string={"since": later}, headers=headers_a).get_json()["observations"] == []

    obs2 = Observation(target="M13", notes="", user_id=user_a.id)
    obs2.observed_at = datetime.now(UTC)
    db.session.add(obs2)
    db.session.commit()
    changed = client.get("/api/sync/pull", query_string={"since": since}, headers=headers_a).get_json()
    assert [o["target"] for o in changed["observations"]] == ["M13"]

    other = client.get("/api/sync/pull", headers=headers_b).get_json()
    assert other["observations"] == []


def test_sync_pull_since_invalido_devolve_400(client):
    _make_user()
    _, headers = _login(client)
    resp = client.get("/api/sync/pull?since=nao-e-data", headers=headers)
    assert resp.status_code == 400
    assert resp.get_json()["error_key"] == "sync_invalid_since"


def test_sync_push_id_de_outro_utilizador_nao_sobrescreve(client):
    owner = _make_user("owner", "pass123")
    other = _make_user("other", "pass456")
    image = GalleryImage(filename="dono.fits", filepath="/uploads/dono.fits", user_id=owner.id)
    db.session.add(image)
    db.session.commit()
    owner_image_id = image.id

    _, headers = _login(client, "other", "pass456")
    resp = client.post(
        "/api/sync/push",
        headers=headers,
        json={
            "observations": [],
            "gallery_images": [{"id": owner_image_id, "filename": "outro.fits", "title": "Outro"}],
        },
    )
    assert resp.status_code == 200
    mapping = resp.get_json()["id_map"]["gallery_images"]
    new_id = mapping[str(owner_image_id)]
    assert new_id != owner_image_id

    original = db.session.get(GalleryImage, owner_image_id)
    assert original.filename == "dono.fits"
    assert original.user_id == owner.id
    created = db.session.get(GalleryImage, new_id)
    assert created.filename == "outro.fits"
    assert created.user_id == other.id


def test_sync_push_corpo_invalido_devolve_400(client):
    _make_user()
    _, headers = _login(client)
    assert client.post("/api/sync/push", headers=headers, json={"observations": "x"}).status_code == 400
    assert client.post("/api/sync/push", headers=headers, data="not-json").status_code == 400
