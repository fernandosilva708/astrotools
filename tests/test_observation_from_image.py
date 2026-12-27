# SPDX-License-Identifier: GPL-2.0-only
"""Testes da criação de observação a partir de imagem da galeria (R1-6)."""

from datetime import datetime
from unittest.mock import patch

import pytest

from app import db
from app.models import GalleryImage, Observation, User


@pytest.fixture(autouse=True)
def _sem_meteorologia_externa():
    """Evita pedidos de rede à API Archive nos testes deste módulo.

    A secção meteorológica dos detalhes é testada em
    ``tests/test_observation_weather.py`` com a API simulada.
    """
    with patch("app.gallery.routes.fetch_observation_weather", return_value=None):
        yield


def _create_user(app, username, *, password="password123"):
    """Helper para criar um utilizador na base de testes."""
    with app.app_context():
        user = User(username=username, email=f"{username}@example.com")
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user.id


def _create_image(app, user_id, *, title="M31 Shot", target="M31 Andromeda", captured_at=None):
    """Helper para criar uma imagem de galeria na base de testes."""
    with app.app_context():
        img = GalleryImage(
            filename=f"{title.replace(' ', '_')}.jpg",
            title=title,
            filepath=f"/tmp/{title.replace(' ', '_')}.jpg",
            user_id=user_id,
            target_name=target,
            captured_at=captured_at or datetime(2026, 12, 22, 22, 30),
        )
        db.session.add(img)
        db.session.commit()
        return img.id


def test_details_page_shows_create_observation_button(client, app):
    """A página de detalhes mostra o botão 'Criar Observação' para imagens sem observação."""
    user_id = _create_user(app, "obs_img1")
    client.post("/auth/login", data={"username": "obs_img1", "password": "password123"})
    img_id = _create_image(app, user_id)

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    assert b"obs_create_from_image" in resp.data
    assert f"from_image={img_id}".encode() in resp.data


def test_add_form_prefilled_from_image(client, app):
    """GET /observations/add?from_image=<id> pré-preenche alvo, data e marca a imagem."""
    user_id = _create_user(app, "obs_img2")
    client.post("/auth/login", data={"username": "obs_img2", "password": "password123"})
    img_id = _create_image(
        app, user_id, target="M42 Orion Nebula", captured_at=datetime(2026, 12, 21, 23, 45)
    )

    resp = client.get(f"/observations/add?from_image={img_id}")
    assert resp.status_code == 200
    assert b'value="M42 Orion Nebula"' in resp.data
    # captured_at em UTC → formulário em fuso local do utilizador (UTC por defeito)
    assert b'value="2026-12-21T23:45"' in resp.data
    # Checkbox da imagem pré-marcada
    assert f'value="{img_id}" checked'.encode() in resp.data


def test_create_observation_from_image_links_image(client, app):
    """Submeter o formulário pré-preenchido cria a observação e associa a imagem."""
    user_id = _create_user(app, "obs_img3")
    client.post("/auth/login", data={"username": "obs_img3", "password": "password123"})
    img_id = _create_image(app, user_id, target="M13 Hercules Cluster")

    resp = client.post(
        "/observations/add",
        data={
            "target": "M13 Hercules Cluster",
            "notes": "Boas condições",
            "observed_at": "2026-12-22T22:30",
            "image_ids": str(img_id),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"registada com sucesso" in resp.data

    with app.app_context():
        obs = Observation.query.filter_by(target="M13 Hercules Cluster").first()
        assert obs is not None
        img = db.session.get(GalleryImage, img_id)
        assert img is not None
        assert img.observation_id == obs.id


def test_from_image_already_linked_redirects(client, app):
    """Imagem já associada a uma observação redirecciona com aviso."""
    user_id = _create_user(app, "obs_img4")
    client.post("/auth/login", data={"username": "obs_img4", "password": "password123"})
    img_id = _create_image(app, user_id)
    with app.app_context():
        obs = Observation(target="X", user_id=user_id)
        db.session.add(obs)
        db.session.commit()
        img = db.session.get(GalleryImage, img_id)
        assert img is not None
        img.observation_id = obs.id
        db.session.commit()

    resp = client.get(f"/observations/add?from_image={img_id}", follow_redirects=True)
    assert resp.status_code == 200
    assert "já está associada".encode() in resp.data


def test_from_image_other_user_is_404(client, app):
    """Imagem de outro utilizador não pode ser pré-preenchida (404)."""
    _create_user(app, "obs_img5_owner")
    other_id = _create_user(app, "obs_img5_intruder")
    client.post("/auth/login", data={"username": "obs_img5_owner", "password": "password123"})
    img_id = _create_image(app, other_id)

    resp = client.get(f"/observations/add?from_image={img_id}")
    assert resp.status_code == 404


def test_details_page_shows_linked_note(client, app):
    """Após associação, a página de detalhes mostra a nota em vez do botão."""
    user_id = _create_user(app, "obs_img6")
    client.post("/auth/login", data={"username": "obs_img6", "password": "password123"})
    img_id = _create_image(app, user_id)
    with app.app_context():
        obs = Observation(target="Y", user_id=user_id)
        db.session.add(obs)
        db.session.commit()
        img = db.session.get(GalleryImage, img_id)
        assert img is not None
        img.observation_id = obs.id
        db.session.commit()

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    # Observação do próprio utilizador: resumo em linha (alvo + link ao diário).
    assert b"obs_linked_to" in resp.data
    assert b"obs_view_in_journal" in resp.data
    assert b"obs_create_from_image" not in resp.data
    assert b"obs_already_linked" not in resp.data


def test_details_page_linked_observation_summary_shows_notes(client, app):
    """O resumo da observação associada mostra notas e data, não só o link."""
    user_id = _create_user(app, "obs_img7")
    client.post("/auth/login", data={"username": "obs_img7", "password": "password123"})
    img_id = _create_image(app, user_id)
    with app.app_context():
        obs = Observation(target="NGC 7000", notes="Regiao larga, filtro UV.", user_id=user_id)
        db.session.add(obs)
        db.session.commit()
        img = db.session.get(GalleryImage, img_id)
        assert img is not None
        img.observation_id = obs.id
        db.session.commit()

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert "NGC 7000" in body
    assert "Regiao larga" in body


def test_details_page_observation_de_outro_utilizador_fallback(client, app):
    """Se a observação ligada não pertence ao utilizador, mostra a nota genérica."""
    user_id = _create_user(app, "obs_img8")
    outro_id = _create_user(app, "obs_img8_outro")
    client.post("/auth/login", data={"username": "obs_img8", "password": "password123"})
    img_id = _create_image(app, user_id)
    with app.app_context():
        # Dados incoerentes: observação de outro utilizador ligada à imagem.
        obs = Observation(target="Z", user_id=outro_id)
        db.session.add(obs)
        db.session.commit()
        img = db.session.get(GalleryImage, img_id)
        assert img is not None
        img.observation_id = obs.id
        db.session.commit()

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    assert b"obs_already_linked" in resp.data
    assert b"obs_linked_to" not in resp.data
    assert b"obs_create_from_image" not in resp.data
