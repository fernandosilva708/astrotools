# SPDX-License-Identifier: GPL-2.0-only
"""Testes da UI de gestão do catálogo celestial (R1-3)."""

from app import db
from app.models import CelestialObject, User


def _create_user(app, username, *, is_admin=False, password="password123"):
    """Helper para criar um utilizador (opcionalmente admin) na base de testes."""
    with app.app_context():
        user = User(username=username, email=f"{username}@example.com", is_admin=is_admin)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user.id


def test_catalog_requires_admin(client, app):
    """Não-admin recebe 403; anónimo é redireccionado; admin acede com 200."""
    # Utilizador normal → 403
    _create_user(app, "cat_plain", is_admin=False)
    client.post("/auth/login", data={"username": "cat_plain", "password": "password123"})
    assert client.get("/config/catalog").status_code == 403
    client.get("/auth/logout")

    # Anónimo → redireccionamento para o login
    assert client.get("/config/catalog").status_code == 302

    # Administrador → 200
    _create_user(app, "cat_admin", is_admin=True)
    client.post("/auth/login", data={"username": "cat_admin", "password": "password123"})
    resp = client.get("/config/catalog")
    assert resp.status_code == 200
    assert "Catálogo Celeste".encode() in resp.data


def test_catalog_create_and_list(client, app):
    """Admin cria um alvo e este aparece na lista com os valores correctos."""
    _create_user(app, "cat_admin2", is_admin=True)
    client.post("/auth/login", data={"username": "cat_admin2", "password": "password123"})

    resp = client.post(
        "/config/catalog",
        data={
            "action": "create",
            "name": "M31 Andromeda Galaxy",
            "ra": "0.712",
            "dec": "41.269",
            "category": "Galáxia",
            "magnitude": "3.4",
            "size_arcmin": "178",
            "description": "Galáxia de Andromeda",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"M31 Andromeda Galaxy" in resp.data
    assert b"criado no cat" in resp.data

    with app.app_context():
        obj = CelestialObject.query.filter_by(name="M31 Andromeda Galaxy").first()
        assert obj is not None
        assert obj.ra == 0.712
        assert obj.dec == 41.269
        assert obj.magnitude == 3.4
        assert obj.size_arcmin == 178.0
        assert obj.category == "Galáxia"


def test_catalog_update(client, app):
    """Admin edita coordenadas de um alvo existente; campos em branco ficam None."""
    _create_user(app, "cat_admin3", is_admin=True)
    client.post("/auth/login", data={"username": "cat_admin3", "password": "password123"})
    with app.app_context():
        obj = CelestialObject(name="NGC 7000", ra=5.0, dec=0.0, category="Nebulosa")
        db.session.add(obj)
        db.session.commit()
        obj_id = obj.id

    resp = client.post(
        "/config/catalog",
        data={
            "action": "update",
            "object_id": str(obj_id),
            "name": "NGC 7000",
            "ra": "22.99",
            "dec": "44.3",
            "category": "Nebulosa",
            "magnitude": "",
            "size_arcmin": "",
            "description": "",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"atualizado no cat" in resp.data

    with app.app_context():
        obj_updated = db.session.get(CelestialObject, obj_id)
        assert obj_updated is not None
        assert obj_updated.ra == 22.99
        assert obj_updated.dec == 44.3
        assert obj_updated.magnitude is None
        assert obj_updated.size_arcmin is None


def test_catalog_delete(client, app):
    """Admin elimina um alvo do catálogo."""
    _create_user(app, "cat_admin4", is_admin=True)
    client.post("/auth/login", data={"username": "cat_admin4", "password": "password123"})
    with app.app_context():
        obj = CelestialObject(name="Alvo Temporario", ra=1.0, dec=1.0)
        db.session.add(obj)
        db.session.commit()
        obj_id = obj.id

    resp = client.post(
        "/config/catalog",
        data={"action": "delete", "object_id": str(obj_id)},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"removido do cat" in resp.data

    with app.app_context():
        assert db.session.get(CelestialObject, obj_id) is None


def test_catalog_validation_errors(client, app):
    """AR fora de intervalo, declinação inválida e nome duplicado são rejeitados."""
    _create_user(app, "cat_admin5", is_admin=True)
    client.post("/auth/login", data={"username": "cat_admin5", "password": "password123"})

    # AR = 25 horas → fora do intervalo [0, 24)
    resp = client.post(
        "/config/catalog",
        data={"action": "create", "name": "Alvo Ruim", "ra": "25", "dec": "10"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"ascens" in resp.data.lower()
    with app.app_context():
        assert CelestialObject.query.filter_by(name="Alvo Ruim").first() is None

    # Declinação = 95 → fora do intervalo
    resp = client.post(
        "/config/catalog",
        data={"action": "create", "name": "Alvo Ruim 2", "ra": "1.0", "dec": "95"},
        follow_redirects=True,
    )
    assert b"declina" in resp.data.lower()
    with app.app_context():
        assert CelestialObject.query.filter_by(name="Alvo Ruim 2").first() is None

    # Nome duplicado (diferença apenas de maiúsculas/minúsculas)
    with app.app_context():
        db.session.add(CelestialObject(name="M42 Orion Nebula", ra=5.588, dec=-5.391))
        db.session.commit()
    resp = client.post(
        "/config/catalog",
        data={"action": "create", "name": "m42 orion nebula", "ra": "5.5", "dec": "-5.4"},
        follow_redirects=True,
    )
    assert b"existe um alvo" in resp.data
    with app.app_context():
        assert CelestialObject.query.count() == 1


def test_catalog_edit_prefill(client, app):
    """GET com ?edit=<id> pré-preenche o formulário com os valores do alvo."""
    _create_user(app, "cat_admin6", is_admin=True)
    client.post("/auth/login", data={"username": "cat_admin6", "password": "password123"})
    with app.app_context():
        obj = CelestialObject(name="M13 Hercules Cluster", ra=16.695, dec=36.46, magnitude=5.8)
        db.session.add(obj)
        db.session.commit()
        obj_id = obj.id

    resp = client.get(f"/config/catalog?edit={obj_id}")
    assert resp.status_code == 200
    assert b"M13 Hercules Cluster" in resp.data
    assert b'value="16.6950"' in resp.data
    assert b'value="36.4600"' in resp.data
    assert b'value="5.80"' in resp.data


def test_catalog_search(client, app):
    """A pesquisa filtra por nome ou categoria."""
    _create_user(app, "cat_admin7", is_admin=True)
    client.post("/auth/login", data={"username": "cat_admin7", "password": "password123"})
    with app.app_context():
        db.session.add_all(
            [
                CelestialObject(name="M31 Andromeda", ra=0.712, dec=41.269, category="Galáxia"),
                CelestialObject(name="M42 Orion", ra=5.588, dec=-5.391, category="Nebulosa"),
            ]
        )
        db.session.commit()

    resp = client.get("/config/catalog?q=galáxia")
    assert resp.status_code == 200
    assert b"<td>M31 Andromeda</td>" in resp.data
    assert b"<td>M42 Orion</td>" not in resp.data

    resp = client.get("/config/catalog?q=M42")
    assert b"<td>M42 Orion</td>" in resp.data
    assert b"<td>M31 Andromeda</td>" not in resp.data


def test_catalog_contador_fora_do_span_traduzivel(client, app):
    """O contador de alvos fica fora do span ``data-i18n`` (sobrevive à tradução).

    O motor i18n do cliente substitui o primeiro nó de texto de um elemento
    ``data-i18n`` pelo valor da chave; se o "(N)" estivesse dentro do span,
    desaparecia ao trocar de idioma. O contador tem de ser renderizado como
    irmão do span, não como seu conteúdo.
    """
    _create_user(app, "cat_count", is_admin=True)
    client.post("/auth/login", data={"username": "cat_count", "password": "password123"})
    with app.app_context():
        db.session.add_all(
            [
                CelestialObject(name="ObjetoUm", ra=1.0, dec=2.0, category="Galáxia"),
                CelestialObject(name="ObjetoDois", ra=3.0, dec=4.0, category="Nebulosa"),
            ]
        )
        db.session.commit()

    resp = client.get("/config/catalog")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # O span traduzível contém apenas o rótulo; o contador é irmão.
    assert '<span data-i18n="catalog_list_title">Alvos no Catálogo</span> (2)' in body
