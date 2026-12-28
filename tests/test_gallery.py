# SPDX-License-Identifier: GPL-2.0-only
import io
from datetime import datetime
from unittest.mock import patch

import pytest

from app import db
from app.models import GalleryImage, User


@pytest.fixture(autouse=True)
def _sem_meteorologia_externa():
    """Evita pedidos de rede à API Archive nos testes deste módulo.

    A secção meteorológica dos detalhes (diário e galeria) é testada em
    ``tests/test_observation_weather.py`` com a API simulada.
    """
    with (
        patch("app.observations.routes.fetch_observation_weather", return_value=None),
        patch("app.gallery.routes.fetch_observation_weather", return_value=None),
    ):
        yield


def create_user(app, username, email, password="password123"):
    """Helper para criar um utilizador na base de testes."""
    with app.app_context():
        user = User(username=username, email=email)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user.id


def test_gallery_upload_valid_and_invalid_extensions(client, app):
    """Testa a validação estrita de extensões no upload da galeria."""
    user_id = create_user(app, "astro1", "astro1@example.com")
    client.post("/auth/login", data={"username": "astro1", "password": "password123"})

    # 1. Upload com extensão inválida (.exe)
    invalid_file = (io.BytesIO(b"dummy content"), "malicioso.exe")
    resp = client.post(
        "/gallery/upload", data={"image": invalid_file, "title": "Tentativa"}, follow_redirects=True
    )
    assert (
        b"Extens\xc3\xa3o de ficheiro n\xc3\xa3o permitida" in resp.data
        or b"permitida" in resp.data
    )

    with app.app_context():
        assert GalleryImage.query.filter_by(user_id=user_id).count() == 0

    # 2. Upload com extensão válida (.jpg)
    valid_file = (io.BytesIO(b"\xff\xd8\xff\xe0..."), "foto_lua.jpg")
    resp = client.post(
        "/gallery/upload", data={"image": valid_file, "title": "Lua Cheia"}, follow_redirects=True
    )
    assert resp.status_code == 200
    with app.app_context():
        img = GalleryImage.query.filter_by(user_id=user_id).first()
        assert img is not None
        assert img.title == "Lua Cheia"


def test_gallery_details_backfills_metadata(client, app, tmp_path, monkeypatch):
    """A página de detalhes preenche retroativamente metadados técnicos em falta."""
    from PIL import Image

    import app.gallery.routes as gallery_routes

    # Direção de uploads isolada para este teste
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)

    # Criar um JPEG Seestar com EXIF (alvo, exposição, ganho, data)
    img = Image.new("RGB", (16, 16))
    exif = img.getexif()
    exif[270] = "NGC 7000"
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[33434] = (30, 1)  # ExposureTime = 30s
    exif_ifd[34855] = 100  # ISOSpeedRatings -> ganho
    exif_ifd[36867] = "2026:01:02 03:04:05"  # DateTimeOriginal
    jpg = upload_dir / "ngc7000.jpg"
    img.save(jpg, exif=exif.tobytes())

    user_id = create_user(app, "backfill_user", "backfill@example.com")
    client.post("/auth/login", data={"username": "backfill_user", "password": "password123"})

    # Registo importado sem metadados técnicos
    with app.app_context():
        image = GalleryImage(
            filename="ngc7000.jpg",
            title="NGC7000",
            filepath=str(jpg),
            user_id=user_id,
        )
        db.session.add(image)
        db.session.commit()
        img_id = image.id

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200

    with app.app_context():
        image = db.session.get(GalleryImage, img_id)
        assert image is not None
        assert image.target_name == "NGC 7000"
        assert image.exposure_time == 30.0
        assert image.gain == 100
        assert image.captured_at == datetime(2026, 1, 2, 3, 4, 5)

    # A página apresenta os dados técnicos preenchidos
    assert b"NGC 7000" in resp.data


def test_gallery_idor_protection(client, app):
    """Testa a proteção contra IDOR: um utilizador não pode aceder nem apagar imagens de outro."""
    u1_id = create_user(app, "vitima", "vitima@example.com")
    create_user(app, "invasor", "invasor@example.com")

    # Criar imagem pertencente à vitima
    with app.app_context():
        img = GalleryImage(
            filename="nebulosa_orion.jpg",
            title="M42 Orion",
            filepath="/tmp/fake_m42.jpg",
            user_id=u1_id,
        )
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    # Iniciar sessão com o utilizador invasor
    client.post("/auth/login", data={"username": "invasor", "password": "password123"})

    # 1. Tentar visualizar detalhes da imagem da vitima -> deve devolver 403 Forbidden
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 403

    # 2. Tentar eliminar a imagem da vitima -> deve devolver 403 Forbidden
    resp = client.post(f"/gallery/delete/{img_id}")
    assert resp.status_code == 403

    # Garantir que a imagem continua intacta na base de dados
    with app.app_context():
        assert db.session.get(GalleryImage, img_id) is not None

    # Iniciar sessão com a vitima e verificar que tem acesso legítimo
    client.get("/auth/logout")
    client.post("/auth/login", data={"username": "vitima", "password": "password123"})

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    assert b"M42 Orion" in resp.data

    # Eliminar validamente
    resp = client.post(f"/gallery/delete/{img_id}", follow_redirects=True)
    assert resp.status_code == 200
    with app.app_context():
        assert db.session.get(GalleryImage, img_id) is None


def test_details_alt_and_title_fall_back_to_filename(client, app):
    """Sem título, o alt/<title>/breadcrumb recorrem ao nome do ficheiro.

    ``GalleryImage.title`` é nullable: se ficar ``None``/vazio, os templates
    não podem renderizar a string "None" nem deixar o alt vazio — usam o
    ``filename`` como fallback (acessibilidade + título de separador legível).
    """
    create_user(app, "sem_titulo", "sem_titulo@example.com")
    client.post("/auth/login", data={"username": "sem_titulo", "password": "password123"})

    with app.app_context():
        owner = User.query.filter_by(username="sem_titulo").first()
        assert owner is not None
        img = GalleryImage(
            filename="nebulosa_orion.jpg",
            title=None,  # estado possível na coluna nullable
            filepath="/tmp/nebulosa_orion.jpg",
            user_id=owner.id,
        )
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # O alt da imagem usa o nome do ficheiro, nunca a string "None".
    assert 'alt="nebulosa_orion.jpg"' in body
    assert 'alt="None"' not in body
    # O título do separador também recorre ao ficheiro.
    assert "<title>nebulosa_orion.jpg — AstroTools</title>" in body


def test_details_target_linka_efemerides(client, app):
    """Com alvo nomeado, os detalhes da galeria ligam às efemérides (ciclo 32).

    Sem alvo, o campo mostra o título como texto simples — títulos não são
    alvos fiáveis (podem ser nomes de ficheiro ou descrições livres).
    """
    create_user(app, "alvo_eph", "alvo_eph@example.com")
    client.post("/auth/login", data={"username": "alvo_eph", "password": "password123"})

    with app.app_context():
        owner = User.query.filter_by(username="alvo_eph").first()
        assert owner is not None
        com_alvo = GalleryImage(
            filename="andromeda.jpg",
            title="M31",
            filepath="/tmp/andromeda.jpg",
            target_name="M31",
            user_id=owner.id,
        )
        sem_alvo = GalleryImage(
            filename="por_do_sol.jpg",
            title="Por do sol",
            filepath="/tmp/por_do_sol.jpg",
            target_name=None,
            user_id=owner.id,
        )
        db.session.add_all([com_alvo, sem_alvo])
        db.session.commit()
        id_com, id_sem = com_alvo.id, sem_alvo.id

    resp = client.get(f"/gallery/details/{id_com}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert '/ephemeris/?target=M31' in body

    resp = client.get(f"/gallery/details/{id_sem}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "/ephemeris/?target=" not in body
    # O título aparece como texto simples no campo alvo.
    assert "Por do sol" in body


def test_upload_triggers_auto_solve(client, app, tmp_path, monkeypatch):
    """O upload manual enfileira plate solving automático quando configurado."""
    import io

    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)

    queued: list[list[int]] = []
    monkeypatch.setattr(
        gallery_routes,
        "schedule_auto_solve",
        lambda app_obj, image_ids: queued.append(list(image_ids)),
    )

    create_user(app, "solve_user", "solve@example.com")
    client.post("/auth/login", data={"username": "solve_user", "password": "password123"})

    valid_file = (io.BytesIO(b"\xff\xd8\xff\xe0..."), "lua.jpg")
    resp = client.post(
        "/gallery/upload", data={"image": valid_file, "title": "Lua"}, follow_redirects=True
    )
    assert resp.status_code == 200
    assert len(queued) == 1
    assert len(queued[0]) == 1


def test_upload_auto_solve_disabled(client, app, tmp_path, monkeypatch):
    """Com AUTO_SOLVE_AFTER_INGEST=0 o upload não enfileira resolução."""
    import io

    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)

    called = []
    monkeypatch.setattr(
        gallery_routes, "schedule_auto_solve", lambda app_obj, ids: called.append(ids)
    )
    app.config["AUTO_SOLVE_AFTER_INGEST"] = False

    create_user(app, "nosolve_user", "nosolve@example.com")
    client.post("/auth/login", data={"username": "nosolve_user", "password": "password123"})

    valid_file = (io.BytesIO(b"\xff\xd8\xff\xe0..."), "marte.jpg")
    resp = client.post(
        "/gallery/upload", data={"image": valid_file, "title": "Marte"}, follow_redirects=True
    )
    assert resp.status_code == 200
    assert called == []


def test_gallery_batch_update_metadata(client, app):
    """A acção 'update' aplica apenas os campos preenchidos às imagens seleccionadas."""
    create_user(app, "batch_user", "batch@example.com")
    create_user(app, "batch_outro", "batch_outro@example.com")
    client.post("/auth/login", data={"username": "batch_user", "password": "password123"})

    with app.app_context():
        img1 = GalleryImage(filename="a.jpg", title="Antigo 1", filepath="uploads/a.jpg", user_id=1)
        img2 = GalleryImage(filename="b.jpg", title="Antigo 2", filepath="uploads/b.jpg", user_id=1)
        # Imagem de outro utilizador não deve ser tocada
        img3 = GalleryImage(filename="c.jpg", title="De outro", filepath="uploads/c.jpg", user_id=2)
        db.session.add_all([img1, img2, img3])
        db.session.commit()
        ids = [img1.id, img2.id, img3.id]

    resp = client.post(
        "/gallery/",
        data={
            "action": "update",
            "image_ids": [str(ids[0]), str(ids[1])],
            "title": "NGC 7000",
            "target_name": "NGC 7000",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Metadados actualizados em 2 imagem" in resp.data

    with app.app_context():
        i1 = db.session.get(GalleryImage, ids[0])
        i2 = db.session.get(GalleryImage, ids[1])
        i3 = db.session.get(GalleryImage, ids[2])
        assert i1 is not None and i2 is not None and i3 is not None
        # Campos preenchidos aplicados; description (em branco) intocada
        assert i1.title == "NGC 7000"
        assert i1.target_name == "NGC 7000"
        assert i1.description is None
        assert i2.title == "NGC 7000"
        # A imagem de outro utilizador não foi seleccionada nem alterada
        assert i3.title == "De outro"


def test_gallery_batch_update_requires_fields(client, app):
    """Sem nenhum campo preenchido, a acção 'update' não altera nada."""
    create_user(app, "batch_novazio", "batch_novazio@example.com")
    client.post("/auth/login", data={"username": "batch_novazio", "password": "password123"})

    with app.app_context():
        img = GalleryImage(filename="x.jpg", title="Original", filepath="uploads/x.jpg", user_id=1)
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.post(
        "/gallery/",
        data={"action": "update", "image_ids": [str(img_id)], "title": ""},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Nenhum campo de edi" in resp.data

    with app.app_context():
        img_stored = db.session.get(GalleryImage, img_id)
        assert img_stored is not None
        assert img_stored.title == "Original"


def test_run_ingest_task_success_schedules_solve(app, monkeypatch):
    """A tarefa de importação copia imagens e enfileira plate solving automático."""
    import app.gallery.routes as gallery_routes

    calls: list[tuple] = []
    queued: list[list[int]] = []

    def fake_ingest(folder_path, user_id, limit=50, collect_ids=None):
        calls.append((folder_path, user_id, limit))
        if collect_ids is not None:
            collect_ids.extend([7, 8])
        return 2

    monkeypatch.setattr(gallery_routes, "ingest_seestar_folder", fake_ingest)
    monkeypatch.setattr(
        gallery_routes, "schedule_auto_solve", lambda app_obj, ids: queued.append(list(ids))
    )

    with app.app_context():
        gallery_routes.run_ingest_task(app.app_context(), "/dados/seestar", 42)

    assert calls == [("/dados/seestar", 42, 50)]
    assert queued == [[7, 8]]
    status = gallery_routes.BackgroundJobService.get_status(
        gallery_routes.INGEST_JOB_KEY, default_result="x"
    )
    assert status["status"] == "completed"
    assert status["last_count"] == 2


def test_run_ingest_task_without_auto_solve(app, monkeypatch):
    """Com AUTO_SOLVE_AFTER_INGEST desactivado a tarefa não enfileira resolução."""
    import app.gallery.routes as gallery_routes

    monkeypatch.setattr(gallery_routes, "ingest_seestar_folder", lambda *a, **k: 1)
    called = []
    monkeypatch.setattr(
        gallery_routes, "schedule_auto_solve", lambda app_obj, ids: called.append(ids)
    )
    app.config["AUTO_SOLVE_AFTER_INGEST"] = False

    with app.app_context():
        gallery_routes.run_ingest_task(app.app_context(), "/dados/seestar", 1)

    assert called == []


def test_run_ingest_task_registers_failure(app, monkeypatch):
    """Uma excepção na importação marca a tarefa como falhada e liberta o estado."""
    import app.gallery.routes as gallery_routes

    def boom(*args, **kwargs):
        raise RuntimeError("disco cheio")

    monkeypatch.setattr(gallery_routes, "ingest_seestar_folder", boom)
    monkeypatch.setattr(gallery_routes, "schedule_auto_solve", lambda app_obj, ids: None)

    with app.app_context():
        gallery_routes.run_ingest_task(app.app_context(), "/dados/seestar", 1)

    status = gallery_routes.BackgroundJobService.get_status(
        gallery_routes.INGEST_JOB_KEY, default_result="x"
    )
    assert status["status"] == "failed"
    assert status["last_count"] == -1
    assert "RuntimeError" in status["last_result"]


def test_index_post_without_selection(client, app):
    """POST sem imagens seleccionadas é rejeitado com aviso."""
    create_user(app, "galsem_user", "galsem@example.com")
    client.post("/auth/login", data={"username": "galsem_user", "password": "password123"})

    resp = client.post("/gallery/", data={"action": "delete"}, follow_redirects=True)
    assert resp.status_code == 200
    assert b"Nenhuma imagem selecionada" in resp.data


def test_index_post_delete_removes_file(client, app, tmp_path, monkeypatch):
    """A acção 'delete' remove a imagem da BD e o ficheiro físico (caminho relativo)."""
    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)

    user_id = create_user(app, "gal_del_user", "gal_del@example.com")
    client.post("/auth/login", data={"username": "gal_del_user", "password": "password123"})

    ficheiro = upload_dir / "foto.jpg"
    ficheiro.write_bytes(b"jpeg-dummy")
    with app.app_context():
        img = GalleryImage(filename="foto.jpg", title="Foto", filepath="foto.jpg", user_id=user_id)
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.post(
        "/gallery/", data={"action": "delete", "image_ids": [str(img_id)]}, follow_redirects=True
    )
    assert resp.status_code == 200
    assert b"Imagens eliminadas" in resp.data
    assert not ficheiro.exists()
    with app.app_context():
        assert db.session.get(GalleryImage, img_id) is None


def test_index_post_associate_action(client, app):
    """A acção 'associate' liga imagens à observação própria; de outro utilizador → 403."""
    from app.models import Observation

    dono_id = create_user(app, "gal_assoc_dono", "gal_assoc_dono@example.com")
    create_user(app, "gal_assoc_outro", "gal_assoc_outro@example.com")
    client.post("/auth/login", data={"username": "gal_assoc_dono", "password": "password123"})

    with app.app_context():
        obs = Observation(target="M31", user_id=dono_id)
        db.session.add(obs)
        img = GalleryImage(filename="a.jpg", title="A", filepath="uploads/a.jpg", user_id=dono_id)
        img_outro = GalleryImage(filename="b.jpg", title="B", filepath="uploads/b.jpg", user_id=2)
        db.session.add_all([img, img_outro])
        db.session.commit()
        obs_propria_id, img_id, img_outro_id = obs.id, img.id, img_outro.id

    # Observação de terceiro → 403
    with app.app_context():
        obs_outra = Observation(target="M42", user_id=2)
        db.session.add(obs_outra)
        db.session.commit()
        obs_outra_id = obs_outra.id

    resp = client.post(
        "/gallery/",
        data={
            "action": "associate",
            "image_ids": [str(img_outro_id)],
            "observation_id": str(obs_outra_id),
        },
    )
    assert resp.status_code == 403

    # Observação própria → associação aplicada
    resp = client.post(
        "/gallery/",
        data={
            "action": "associate",
            "image_ids": [str(img_id)],
            "observation_id": str(obs_propria_id),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Imagens associadas" in resp.data
    with app.app_context():
        img_a = db.session.get(GalleryImage, img_id)
        img_b = db.session.get(GalleryImage, img_outro_id)
        assert img_a is not None and img_a.observation_id == obs_propria_id
        # Imagem de outro utilizador nunca é tocada
        assert img_b is not None and img_b.observation_id is None


def test_index_post_associate_sem_observacao_avisa(client, app):
    """Associar sem observação seleccionada mostra aviso (não é um no-op silencioso)."""
    dono_id = create_user(app, "gal_assoc_vazio", "gal_assoc_vazio@example.com")
    client.post("/auth/login", data={"username": "gal_assoc_vazio", "password": "password123"})

    with app.app_context():
        img = GalleryImage(filename="c.jpg", title="C", filepath="uploads/c.jpg", user_id=dono_id)
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.post(
        "/gallery/",
        data={"action": "associate", "image_ids": [str(img_id)], "observation_id": ""},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "Selecione uma observação" in resp.data.decode()
    # A imagem não foi associada a nada.
    with app.app_context():
        img_c = db.session.get(GalleryImage, img_id)
        assert img_c is not None and img_c.observation_id is None


def test_index_post_update_with_description(client, app):
    """A acção 'update' aplica também a descrição quando preenchida."""
    user_id = create_user(app, "gal_upd_desc", "gal_upd_desc@example.com")
    client.post("/auth/login", data={"username": "gal_upd_desc", "password": "password123"})

    with app.app_context():
        img = GalleryImage(filename="c.jpg", title="C", filepath="uploads/c.jpg", user_id=user_id)
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.post(
        "/gallery/",
        data={
            "action": "update",
            "image_ids": [str(img_id)],
            "description": "Captura de 30s com filtro L",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    with app.app_context():
        img_stored = db.session.get(GalleryImage, img_id)
        assert img_stored is not None
        assert img_stored.description == "Captura de 30s com filtro L"


def test_index_filters_search_solved_backup_target(client, app):
    """Os filtros de pesquisa, resolução, backup e alvo restringem a lista."""
    user_id = create_user(app, "gal_filtros", "gal_filtros@example.com")
    create_user(app, "gal_filtros_outro", "gal_filtros_outro@example.com")
    client.post("/auth/login", data={"username": "gal_filtros", "password": "password123"})

    with app.app_context():
        db.session.add_all(
            [
                GalleryImage(
                    filename="orion.jpg",
                    title="Nebulosa de Orion",
                    target_name="M42",
                    filepath="uploads/orion.jpg",
                    plate_solved=True,
                    backup_status=True,
                    user_id=user_id,
                ),
                GalleryImage(
                    filename="lua.jpg",
                    title="Lua Cheia",
                    target_name="Lua",
                    filepath="uploads/lua.jpg",
                    plate_solved=False,
                    backup_status=False,
                    user_id=user_id,
                ),
                GalleryImage(
                    filename="xyz.jpg",
                    title="De outro utilizador",
                    target_name="M42",
                    filepath="uploads/xyz.jpg",
                    plate_solved=True,
                    backup_status=True,
                    user_id=2,
                ),
            ]
        )
        db.session.commit()

    body = client.get("/gallery/?q=orion").get_data(as_text=True)
    assert "Nebulosa de Orion" in body
    assert "Lua Cheia" not in body

    body = client.get("/gallery/?solved=no").get_data(as_text=True)
    assert "Lua Cheia" in body
    assert "Nebulosa de Orion" not in body

    body = client.get("/gallery/?solved=yes").get_data(as_text=True)
    assert "Nebulosa de Orion" in body
    assert "Lua Cheia" not in body

    body = client.get("/gallery/?backup=yes").get_data(as_text=True)
    assert "Nebulosa de Orion" in body
    assert "Lua Cheia" not in body

    body = client.get("/gallery/?backup=no").get_data(as_text=True)
    assert "Lua Cheia" in body
    assert "Nebulosa de Orion" not in body

    body = client.get("/gallery/?target=M42").get_data(as_text=True)
    assert "Nebulosa de Orion" in body
    assert "Lua Cheia" not in body


def test_upload_without_file_is_rejected(client, app):
    """POST de upload sem ficheiro mostra aviso e não cria registo."""
    create_user(app, "gal_sem_file", "gal_sem_file@example.com")
    client.post("/auth/login", data={"username": "gal_sem_file", "password": "password123"})

    resp = client.post("/gallery/upload", data={"title": "Sem ficheiro"}, follow_redirects=True)
    assert resp.status_code == 200
    assert b"Nenhum ficheiro selecionado" in resp.data


def test_upload_exception_rolls_back_and_removes_file(client, app, tmp_path, monkeypatch):
    """Falha na extração de metadados reverte a transacção e apaga o ficheiro parcial."""
    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)
    monkeypatch.setattr(gallery_routes, "schedule_auto_solve", lambda app_obj, ids: None)

    def boom(filepath):
        raise OSError("ficheiro corrompido")

    monkeypatch.setattr(gallery_routes, "extract_image_metadata", boom)

    user_id = create_user(app, "gal_boom", "gal_boom@example.com")
    client.post("/auth/login", data={"username": "gal_boom", "password": "password123"})

    import io

    import pytest

    with pytest.raises(OSError):
        client.post(
            "/gallery/upload",
            data={"image": (io.BytesIO(b"\xff\xd8\xff"), "boa.jpg"), "title": "Boa"},
            follow_redirects=True,
        )

    assert list(upload_dir.iterdir()) == []
    with app.app_context():
        from app.models import GalleryImage

        assert GalleryImage.query.filter_by(user_id=user_id).count() == 0


def test_ingest_route_requires_configured_path(client, app):
    """Sem SEESTAR_IMPORT_PATH configurado a importação é recusada."""
    create_user(app, "gal_ing_noconf", "gal_ing_noconf@example.com")
    client.post("/auth/login", data={"username": "gal_ing_noconf", "password": "password123"})

    resp = client.post("/gallery/ingest", follow_redirects=True)
    assert resp.status_code == 200
    assert b"n\xc3\xa3o est\xc3\xa1 configurado" in resp.data


def test_ingest_route_rejects_traversal_path(client, app):
    """Um caminho com segmentos '..' é rejeitado pela validação."""
    create_user(app, "gal_ing_trav", "gal_ing_trav@example.com")
    client.post("/auth/login", data={"username": "gal_ing_trav", "password": "password123"})
    app.config["SEESTAR_IMPORT_PATH"] = "../seestar"

    resp = client.post("/gallery/ingest", follow_redirects=True)
    assert resp.status_code == 200
    assert b"segmentos" in resp.data


def test_ingest_route_respects_running_job(client, app, tmp_path):
    """Com uma importação em curso (lock activo) a nova é recusada."""
    import app.gallery.routes as gallery_routes
    from app.jobs import BackgroundJobService

    user_id = create_user(app, "gal_ing_busy", "gal_ing_busy@example.com")
    client.post("/auth/login", data={"username": "gal_ing_busy", "password": "password123"})
    app.config["SEESTAR_IMPORT_PATH"] = str(tmp_path)

    with app.app_context():
        job = BackgroundJobService.acquire(
            job_type="gallery_ingest",
            resource_key=gallery_routes.INGEST_JOB_KEY,
            user_id=user_id,
        )
    assert job is not None

    resp = client.post("/gallery/ingest", follow_redirects=True)
    assert resp.status_code == 200
    assert b"J\xc3\xa1 existe uma importa\xc3\xa7\xc3\xa3o em curso" in resp.data


def test_ingest_route_starts_background_thread(client, app, tmp_path, monkeypatch):
    """Com caminho válido e sem lock, arranca uma thread e confirma o pedido."""
    import app.gallery.routes as gallery_routes

    class FakeThread:
        instances: list = []

        def __init__(self, target=None, args=(), **kwargs):
            FakeThread.instances.append((target, args))
            self.daemon = False

        def start(self):
            pass

    monkeypatch.setattr(gallery_routes.threading, "Thread", FakeThread)
    FakeThread.instances = []

    user_id = create_user(app, "gal_ing_ok", "gal_ing_ok@example.com")
    client.post("/auth/login", data={"username": "gal_ing_ok", "password": "password123"})
    app.config["SEESTAR_IMPORT_PATH"] = str(tmp_path)

    try:
        resp = client.post("/gallery/ingest", follow_redirects=True)
        assert resp.status_code == 200
        assert b"Importa\xc3\xa7\xc3\xa3o de imagens iniciada" in resp.data
        assert len(FakeThread.instances) == 1
        target, args = FakeThread.instances[0]
        assert target is gallery_routes.run_ingest_task
        assert args[1] == str(tmp_path.resolve())
        assert args[2] == user_id
    finally:
        gallery_routes.ingest_status["running"] = False


def test_details_post_updates_fields(client, app):
    """O POST nos detalhes actualiza título, descrição e alvo."""
    user_id = create_user(app, "gal_det_post", "gal_det_post@example.com")
    client.post("/auth/login", data={"username": "gal_det_post", "password": "password123"})

    with app.app_context():
        img = GalleryImage(
            filename="d.jpg", title="Antigo", filepath="uploads/d.jpg", user_id=user_id
        )
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.post(
        f"/gallery/details/{img_id}",
        data={"title": "Novo título", "description": "Nova descrição", "target_name": "M31"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Detalhes atualizados com sucesso" in resp.data
    with app.app_context():
        img_stored = db.session.get(GalleryImage, img_id)
        assert img_stored is not None
        assert img_stored.title == "Novo título"
        assert img_stored.description == "Nova descrição"
        assert img_stored.target_name == "M31"


def test_backfill_skips_complete_metadata(client, app, tmp_path, monkeypatch):
    """Imagem com todos os metadados técnicos não dispara nova extração."""
    from datetime import datetime as dt

    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)

    def boom(filepath):
        raise AssertionError("não deveria ser chamado")

    monkeypatch.setattr(gallery_routes, "extract_image_metadata", boom)

    user_id = create_user(app, "gal_bf_completo", "gal_bf_completo@example.com")
    client.post("/auth/login", data={"username": "gal_bf_completo", "password": "password123"})

    with app.app_context():
        img = GalleryImage(
            filename="completa.jpg",
            title="Completa",
            filepath=str(upload_dir / "completa.jpg"),
            target_name="M45",
            exposure_time=10.0,
            gain=50,
            captured_at=dt(2026, 5, 1, 22, 0, 0),
            user_id=user_id,
        )
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200


def test_backfill_relative_filepath_uses_upload_dir(client, app, tmp_path, monkeypatch):
    """Caminho relativo na BD é resolvido contra o directório de uploads."""
    from PIL import Image

    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)

    img = Image.new("RGB", (8, 8))
    exif = img.getexif()
    exif[270] = "NGC 6960"
    jpg = upload_dir / "relativa.jpg"
    img.save(jpg, exif=exif.tobytes())

    user_id = create_user(app, "gal_bf_rel", "gal_bf_rel@example.com")
    client.post("/auth/login", data={"username": "gal_bf_rel", "password": "password123"})

    with app.app_context():
        image = GalleryImage(
            filename="relativa.jpg",
            title="Relativa",
            filepath="relativa.jpg",  # caminho relativo → resolvido na página
            user_id=user_id,
        )
        db.session.add(image)
        db.session.commit()
        img_id = image.id

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    with app.app_context():
        image = db.session.get(GalleryImage, img_id)
        assert image is not None
        assert image.target_name == "NGC 6960"


def test_backfill_swallows_extraction_error(client, app, tmp_path, monkeypatch):
    """Falha na extração de metadados não quebra a página de detalhes."""
    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)

    def boom(filepath):
        raise ValueError("FITS inválido")

    monkeypatch.setattr(gallery_routes, "extract_image_metadata", boom)

    user_id = create_user(app, "gal_bf_boom", "gal_bf_boom@example.com")
    client.post("/auth/login", data={"username": "gal_bf_boom", "password": "password123"})

    ficheiro = upload_dir / "corrompida.fits"
    ficheiro.write_bytes(b"CONTRO=DEGLOBO")
    with app.app_context():
        img = GalleryImage(
            filename="corrompida.fits",
            title="Corrompida",
            filepath=str(ficheiro),
            user_id=user_id,
        )
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    with app.app_context():
        img_stored = db.session.get(GalleryImage, img_id)
        assert img_stored is not None
        assert img_stored.target_name is None


def test_remove_image_file_swallows_errors(client, app, monkeypatch):
    """Se a resolução do directório falhar, a imagem é removida da BD na mesma."""
    import app.gallery.routes as gallery_routes

    def boom():
        raise OSError("directório indisponível")

    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", boom)

    user_id = create_user(app, "gal_rm_err", "gal_rm_err@example.com")
    client.post("/auth/login", data={"username": "gal_rm_err", "password": "password123"})

    with app.app_context():
        img = GalleryImage(filename="e.jpg", title="E", filepath="uploads/e.jpg", user_id=user_id)
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.post(
        "/gallery/", data={"action": "delete", "image_ids": [str(img_id)]}, follow_redirects=True
    )
    assert resp.status_code == 200
    with app.app_context():
        assert db.session.get(GalleryImage, img_id) is None


def test_gallery_index_observacao_dropdown_render(client, app):
    """O dropdown de associação renderiza as observações do utilizador.

    A rota consulta apenas ``id``/``target``/``observed_at`` (named tuples)
    para não carregar ``notes``; este teste garante que o template continua a
    receber linhas com esses atributos acessíveis.
    """
    from app.models import Observation

    user_id = create_user(app, "gal_dd", "gal_dd@example.com")
    client.post("/auth/login", data={"username": "gal_dd", "password": "password123"})

    with app.app_context():
        obs = Observation(target="M31", user_id=user_id, notes="x" * 500)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    resp = client.get("/gallery/")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert f'value="{obs_id}"' in body
    assert "M31" in body
    # A observação de outro utilizador nunca aparece no dropdown.
    outro_id = create_user(app, "gal_dd2", "gal_dd2@example.com")
    with app.app_context():
        outra = Observation(target="M42", user_id=outro_id)
        db.session.add(outra)
        db.session.commit()
    resp2 = client.get("/gallery/")
    assert "M42" not in resp2.data.decode()


def test_details_page_has_download_original_link(client, app, tmp_path, monkeypatch):
    """A página de detalhes liga ao ficheiro original (download), não só à pré-visualização."""
    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)

    fits_path = upload_dir / "captura.fits"
    fits_path.write_bytes(b"FITSESCHEMA")
    user_id = create_user(app, "dl_user", "dl@example.com")
    client.post("/auth/login", data={"username": "dl_user", "password": "password123"})
    with app.app_context():
        image = GalleryImage(
            filename="captura.fits",
            title="Captura",
            filepath=str(fits_path),
            user_id=user_id,
        )
        db.session.add(image)
        db.session.commit()
        image_id = image.id

    resp = client.get(f"/gallery/details/{image_id}")
    assert resp.status_code == 200
    body = resp.data.decode()
    # Link de download aponta para serve_image (ficheiro completo) e não para a miniatura.
    assert f'href="/gallery/image/{image_id}"' in body
    assert "download" in body
    assert 'data-i18n="gallery_download_original"' in body


def test_details_purged_image_hides_download_and_shows_note(client, app, tmp_path, monkeypatch):
    """Imagem com o original purgado: sem link de download, com nota explicativa."""
    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)

    user_id = create_user(app, "purged_user", "purged@example.com")
    client.post("/auth/login", data={"username": "purged_user", "password": "password123"})
    with app.app_context():
        image = GalleryImage(
            filename="sumido.fits",
            title="Sumido",
            filepath=str(upload_dir / "sumido.fits"),  # ficheiro nunca existiu
            user_id=user_id,
        )
        db.session.add(image)
        db.session.commit()
        image_id = image.id

    resp = client.get(f"/gallery/details/{image_id}")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert f'href="/gallery/image/{image_id}"' not in body
    assert 'data-i18n="gallery_purged_note"' in body


def test_index_shows_purged_badge(client, app):
    """Cartão com upload_status='purged' mostra o selo 'Original no backup'."""
    user_id = create_user(app, "badge_user", "badge@example.com")
    client.post("/auth/login", data={"username": "badge_user", "password": "password123"})
    with app.app_context():
        image = GalleryImage(
            filename="purged.jpg",
            title="Purgada",
            filepath="/tmp/purged.jpg",
            user_id=user_id,
            upload_status="purged",
        )
        db.session.add(image)
        db.session.commit()

    resp = client.get("/gallery/")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert 'data-i18n="gallery_purged_badge"' in body
    assert "badge-purged" in body


# ---------------------------------------------------------------------------
# Navegação anterior/seguinte na página de detalhes
# ---------------------------------------------------------------------------


def _nav_user_with_images(app, count=3):
    """Cria um utilizador com ``count`` imagens em ordem temporal crescente.

    Devolve ``(user_id, [ids do mais antigo ao mais recente])``. O
    ``created_at`` é controlado explicitamente para fixar a ordenação do
    índice (descendente) e da navegação.
    """
    user_id = create_user(app, f"nav_{count}_{id(app)}", f"nav_{count}_{id(app)}@example.com")
    base = datetime(2026, 12, 20, 20, 0, 0)
    ids = []
    with app.app_context():
        for i in range(count):
            img = GalleryImage(
                filename=f"nav_{i}.jpg",
                title=f"Imagem {i}",
                filepath=f"uploads/nav_{i}.jpg",
                created_at=base.replace(hour=20 + i),
                user_id=user_id,
            )
            db.session.add(img)
        db.session.commit()
        rows = (
            GalleryImage.query.filter_by(user_id=user_id)
            .order_by(GalleryImage.created_at.asc())
            .all()
        )
        ids = [r.id for r in rows]
    return user_id, ids


def test_gallery_details_navigation_prev_next(client, app):
    """A página de detalhes liga à imagem anterior e seguinte da mesma lista."""
    user_id, ids = _nav_user_with_images(app, count=3)
    client.post("/auth/login", data={"username": f"nav_3_{id(app)}", "password": "password123"})

    # O índice é descendente (mais recente primeiro); a imagem do meio é
    # ids[1]. "Anterior" = mais recente (ids[2]); "seguinte" = mais antiga (ids[0]).
    middle = ids[1]
    resp = client.get(f"/gallery/details/{middle}")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert 'data-i18n="nav_prev"' in body
    assert 'data-i18n="nav_next"' in body
    # O link "Anterior" aponta para a imagem mais recente.
    assert f"/gallery/details/{ids[2]}" in body
    # O link "Seguinte" aponta para a imagem mais antiga.
    assert f"/gallery/details/{ids[0]}" in body


def test_gallery_details_navigation_boundaries(client, app):
    """Nos extremos falta um dos links (mais antiga não tem 'seguinte')."""
    user_id, ids = _nav_user_with_images(app, count=3)
    client.post("/auth/login", data={"username": f"nav_3_{id(app)}", "password": "password123"})

    # Mais antiga (ids[0]): sem "seguinte", mas com "anterior".
    oldest_body = client.get(f"/gallery/details/{ids[0]}").data.decode()
    assert 'data-i18n="nav_prev"' in oldest_body
    assert 'data-i18n="nav_next"' not in oldest_body

    # Mais recente (ids[2]): sem "anterior", mas com "seguinte".
    newest_body = client.get(f"/gallery/details/{ids[2]}").data.decode()
    assert 'data-i18n="nav_next"' in newest_body
    assert 'data-i18n="nav_prev"' not in newest_body


def test_gallery_details_navigation_preserves_filters(client, app):
    """A navegação reinterpreta os filtros do índice (não sai do contexto)."""
    user_id = create_user(app, "nav_filt", "nav_filt@example.com")
    base = datetime(2026, 12, 20, 20, 0, 0)
    with app.app_context():
        # Três imagens: duas resolvidas e uma não resolvida no meio.
        rows = [
            GalleryImage(
                filename="a.jpg",
                title="A",
                filepath="uploads/a.jpg",
                plate_solved=True,
                created_at=base.replace(hour=20),
                user_id=user_id,
            ),
            GalleryImage(
                filename="b.jpg",
                title="B",
                filepath="uploads/b.jpg",
                plate_solved=False,
                created_at=base.replace(hour=21),
                user_id=user_id,
            ),
            GalleryImage(
                filename="c.jpg",
                title="C",
                filepath="uploads/c.jpg",
                plate_solved=True,
                created_at=base.replace(hour=22),
                user_id=user_id,
            ),
        ]
        db.session.add_all(rows)
        db.session.commit()
        ids = [r.id for r in rows]  # ids[0]=A(20h), ids[1]=B(21h), ids[2]=C(22h)

    client.post("/auth/login", data={"username": "nav_filt", "password": "password123"})

    # Com solved=yes, a imagem C (mais recente resolvida) só navega entre as
    # resolvidas: "seguinte" deve ser A (ids[0]), saltando a B não resolvida.
    body = client.get(f"/gallery/details/{ids[2]}?solved=yes").data.decode()
    assert f"/gallery/details/{ids[0]}" in body
    assert f"/gallery/details/{ids[1]}" not in body
    # O link "Voltar à Galeria" preserva o filtro solved=yes.
    assert "solved=yes" in body


def test_gallery_index_details_link_carries_filters(client, app):
    """O link de detalhes do índice transmite os filtros activos."""
    user_id = create_user(app, "nav_link", "nav_link@example.com")
    with app.app_context():
        img = GalleryImage(
            filename="l.jpg",
            title="L",
            filepath="uploads/l.jpg",
            plate_solved=True,
            user_id=user_id,
        )
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    client.post("/auth/login", data={"username": "nav_link", "password": "password123"})
    body = client.get("/gallery/?solved=yes").data.decode()
    assert f"/gallery/details/{img_id}" in body
    # Os filtros viajam no link para a página de detalhes os reinterpretrar.
    assert "solved=yes" in body


def test_gallery_index_sort_captured(client, app):
    """``?sort=captured`` ordena pela data de captura; por omissão, pelo upload."""
    user_id = create_user(app, "sort_cap", "sort_cap@example.com")
    base = datetime(2026, 12, 20, 20, 0, 0)
    with app.app_context():
        # Upload em ordem crescente (A→C) mas capturas em ordem inversa
        # (A mais recente, C mais antiga): as duas ordenações divergem.
        rows = [
            GalleryImage(
                filename="s_a.jpg",
                title="A",
                filepath="uploads/s_a.jpg",
                created_at=base.replace(hour=20),
                captured_at=base.replace(hour=23),
                user_id=user_id,
            ),
            GalleryImage(
                filename="s_b.jpg",
                title="B",
                filepath="uploads/s_b.jpg",
                created_at=base.replace(hour=21),
                captured_at=base.replace(hour=22),
                user_id=user_id,
            ),
            GalleryImage(
                filename="s_c.jpg",
                title="C",
                filepath="uploads/s_c.jpg",
                created_at=base.replace(hour=22),
                captured_at=base.replace(hour=21),
                user_id=user_id,
            ),
        ]
        db.session.add_all(rows)
        db.session.commit()
        ids = [r.id for r in rows]  # ids[0]=A, ids[1]=B, ids[2]=C

    client.post("/auth/login", data={"username": "sort_cap", "password": "password123"})

    # Por omissão (upload descendente): C, B, A.
    default_body = client.get("/gallery/").data.decode()
    assert default_body.index(f"/gallery/details/{ids[2]}") < default_body.index(
        f"/gallery/details/{ids[0]}"
    )

    # Com sort=captured: A (captura 23h), B (22h), C (21h).
    captured_body = client.get("/gallery/?sort=captured").data.decode()
    assert captured_body.index(f"/gallery/details/{ids[0]}") < captured_body.index(
        f"/gallery/details/{ids[2]}"
    )
    # O select reflecte a ordenação activa.
    assert 'name="sort"' in captured_body
    assert 'value="captured" selected' in captured_body

    # Valor inválido é ignorado (degradação para a ordenação por omissão).
    invalid_body = client.get("/gallery/?sort=inventado").data.decode()
    assert 'value="captured" selected' not in invalid_body


def test_gallery_sort_captured_coalesce_fallback(client, app):
    """Imagens sem data de captura caem na data de upload (coalesce)."""
    user_id = create_user(app, "sort_coal", "sort_coal@example.com")
    base = datetime(2026, 12, 20, 20, 0, 0)
    with app.app_context():
        rows = [
            # Sem captured_at: a chave é o created_at (20h).
            GalleryImage(
                filename="c_a.jpg",
                title="A",
                filepath="uploads/c_a.jpg",
                created_at=base.replace(hour=20),
                user_id=user_id,
            ),
            # Com captured_at mais recente que o upload de A.
            GalleryImage(
                filename="c_b.jpg",
                title="B",
                filepath="uploads/c_b.jpg",
                created_at=base.replace(hour=21),
                captured_at=base.replace(hour=23),
                user_id=user_id,
            ),
        ]
        db.session.add_all(rows)
        db.session.commit()
        ids = [r.id for r in rows]  # ids[0]=A, ids[1]=B

    client.post("/auth/login", data={"username": "sort_coal", "password": "password123"})
    body = client.get("/gallery/?sort=captured").data.decode()
    # B (captura 23h) antes de A (chave = upload 20h).
    assert body.index(f"/gallery/details/{ids[1]}") < body.index(f"/gallery/details/{ids[0]}")


def test_gallery_card_date_matches_sort_key(client, app):
    """O cartão mostra a data da chave de ordenação activa (captura vs upload)."""
    user_id = create_user(app, "card_date", "card_date@example.com")
    with app.app_context():
        # Captura em 2024, upload em 2026: as datas divergem claramente.
        img = GalleryImage(
            filename="cd.jpg",
            title="CD",
            filepath="uploads/cd.jpg",
            created_at=datetime(2026, 12, 20, 12, 0),
            captured_at=datetime(2024, 6, 15, 12, 0),
            user_id=user_id,
        )
        db.session.add(img)
        db.session.commit()

    client.post("/auth/login", data={"username": "card_date", "password": "password123"})

    # Ordenação por captura: o cartão mostra a data de captura (2024).
    captured_body = client.get("/gallery/?sort=captured").data.decode()
    assert "2024-06-15" in captured_body
    assert "2026-12-20" not in captured_body

    # Ordenação por omissão (upload): o cartão mostra a data de upload (2026).
    default_body = client.get("/gallery/").data.decode()
    assert "2026-12-20" in default_body
    assert "2024-06-15" not in default_body


def test_gallery_nav_respects_sort_captured(client, app):
    """A navegação anterior/seguinte na página de detalhes respeita sort=captured."""
    user_id = create_user(app, "sort_nav", "sort_nav@example.com")
    base = datetime(2026, 12, 20, 20, 0, 0)
    with app.app_context():
        rows = [
            GalleryImage(
                filename="n_a.jpg",
                title="A",
                filepath="uploads/n_a.jpg",
                created_at=base.replace(hour=20),
                captured_at=base.replace(hour=23),
                user_id=user_id,
            ),
            GalleryImage(
                filename="n_b.jpg",
                title="B",
                filepath="uploads/n_b.jpg",
                created_at=base.replace(hour=21),
                captured_at=base.replace(hour=21),
                user_id=user_id,
            ),
        ]
        db.session.add_all(rows)
        db.session.commit()
        ids = [r.id for r in rows]  # ids[0]=A (captura 23h), ids[1]=B (21h)

    client.post("/auth/login", data={"username": "sort_nav", "password": "password123"})
    # Com sort=captured a lista é A, B: em B, "anterior" é A.
    body = client.get(f"/gallery/details/{ids[1]}?sort=captured").data.decode()
    assert f"/gallery/details/{ids[0]}" in body
    # O filtro sort=captured viaja no link "Voltar à Galeria".
    assert "sort=captured" in body


def test_gallery_unlink_desassocia_imagem(client, app):
    """A rota /unlink/<id> desassocia a imagem própria; de outro utilizador → 403."""
    from app.models import Observation

    dono_id = create_user(app, "gal_unlink_dono", "gal_unlink_dono@example.com")
    create_user(app, "gal_unlink_outro", "gal_unlink_outro@example.com")
    client.post("/auth/login", data={"username": "gal_unlink_dono", "password": "password123"})

    with app.app_context():
        obs = Observation(target="M31", user_id=dono_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
        img = GalleryImage(
            filename="u.jpg",
            title="U",
            filepath="uploads/u.jpg",
            user_id=dono_id,
            observation_id=obs_id,
        )
        img_outro = GalleryImage(
            filename="v.jpg",
            title="V",
            filepath="uploads/v.jpg",
            user_id=2,
            observation_id=obs_id,
        )
        db.session.add_all([img, img_outro])
        db.session.commit()
        img_id, img_outro_id = img.id, img_outro.id

    # Imagem de terceiro → 403
    resp = client.post(f"/gallery/unlink/{img_outro_id}")
    assert resp.status_code == 403

    # Imagem própria → desassociada (imagem mantida)
    resp = client.post(f"/gallery/unlink/{img_id}", follow_redirects=True)
    assert resp.status_code == 200
    assert "Imagem desassociada" in resp.data.decode()
    with app.app_context():
        img_u = db.session.get(GalleryImage, img_id)
        img_v = db.session.get(GalleryImage, img_outro_id)
        assert img_u is not None and img_u.observation_id is None
        # A imagem de outro utilizador nunca é tocada.
        assert img_v is not None and img_v.observation_id == obs_id


def test_gallery_unlink_sem_ligacao_avisa(client, app):
    """Desassociar uma imagem sem ligação mostra aviso (não rebenta)."""
    dono_id = create_user(app, "gal_unlink_vazio", "gal_unlink_vazio@example.com")
    client.post("/auth/login", data={"username": "gal_unlink_vazio", "password": "password123"})

    with app.app_context():
        img = GalleryImage(filename="w.jpg", title="W", filepath="uploads/w.jpg", user_id=dono_id)
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.post(f"/gallery/unlink/{img_id}", follow_redirects=True)
    assert resp.status_code == 200
    assert "não está associada" in resp.data.decode()


def test_gallery_details_link_ver_no_diario_aponta_para_detalhes(client, app):
    """O link "ver no diário" da ficha da imagem leva à página de detalhes da observação."""
    from app.models import Observation

    dono_id = create_user(app, "gal_vdono", "gal_vdono@example.com")
    client.post("/auth/login", data={"username": "gal_vdono", "password": "password123"})

    with app.app_context():
        obs = Observation(target="M27", user_id=dono_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
        img = GalleryImage(
            filename="dumbbell.jpg",
            title="Dumbbell",
            filepath="uploads/dumbbell.jpg",
            user_id=dono_id,
            observation_id=obs_id,
        )
        db.session.add(img)
        db.session.commit()
        img_id = img.id

    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.data.decode()
    # O resumo da observação liga à sua página de detalhes (não à lista geral).
    assert f"/observations/details/{obs_id}" in body


# -- exportação CSV da galeria ---------------------------------------------------


def test_gallery_export_csv(client, app):
    """A exportação CSV devolve apenas as imagens do utilizador autenticado."""
    u1_id = create_user(app, "galeria_csv", "galeria_csv@example.com")
    u2_id = create_user(app, "galeria_csv_outro", "galeria_csv_outro@example.com")

    with app.app_context():
        img = GalleryImage(
            filename="m31.tif",
            title="M31",
            filepath="/fake/m31.tif",
            user_id=u1_id,
            target_name="M31",
            ra=10.684,
            dec=41.269,
            exposure_time=120.0,
            gain=100,
            plate_solved=True,
            backup_status=True,
        )
        db.session.add(img)
        img_other = GalleryImage(
            filename="m42.tif",
            title="M42",
            filepath="/fake/m42.tif",
            user_id=u2_id,
            target_name="M42",
        )
        db.session.add(img_other)
        db.session.commit()

    client.post("/auth/login", data={"username": "galeria_csv", "password": "password123"})
    resp = client.get("/gallery/export.csv")
    assert resp.status_code == 200
    assert resp.mimetype == "text/csv"
    assert "attachment" in resp.headers.get("Content-Disposition", "")
    assert "galeria_" in resp.headers.get("Content-Disposition", "")

    content = resp.data.decode("utf-8")
    assert "m31.tif" in content
    assert "M31" in content
    assert "10.684" in content
    assert "120.0" in content
    # Imagem de outro utilizador não aparece no CSV.
    assert "m42.tif" not in content


def test_gallery_export_csv_respeita_filtros(client, app):
    """O CSV respeita os filtros activos (mesmo padrão do índice)."""
    u_id = create_user(app, "galeria_filt", "galeria_filt@example.com")
    with app.app_context():
        resolvida = GalleryImage(
            filename="resolvida.tif",
            filepath="/fake/resolvida.tif",
            user_id=u_id,
            plate_solved=True,
        )
        por_resolver = GalleryImage(
            filename="pendente.tif",
            filepath="/fake/pendente.tif",
            user_id=u_id,
            plate_solved=False,
        )
        db.session.add_all([resolvida, por_resolver])
        db.session.commit()

    client.post("/auth/login", data={"username": "galeria_filt", "password": "password123"})
    resp = client.get("/gallery/export.csv?solved=yes")
    assert resp.status_code == 200
    content = resp.data.decode("utf-8")
    assert "resolvida.tif" in content
    assert "pendente.tif" not in content


def test_gallery_export_csv_requires_login(client, app):
    """Sem sessão, a exportação redirecciona para o início de sessão."""
    resp = client.get("/gallery/export.csv", follow_redirects=False)
    assert resp.status_code in (302, 401)


def test_details_solve_history_badges_have_i18n(client, app):
    """O histórico de resolução dos detalhes traz ``data-i18n`` por estado."""
    from app.models import PlateSolveAttempt

    user_id = create_user(app, "hist_i18n", "hist_i18n@example.com")
    client.post("/auth/login", data={"username": "hist_i18n", "password": "password123"})

    with app.app_context():
        image = GalleryImage(
            filename="hist.jpg",
            title="Hist",
            filepath="/fake/hist.jpg",
            user_id=user_id,
        )
        db.session.add(image)
        db.session.commit()
        image_id = image.id
        db.session.add(
            PlateSolveAttempt(
                image_id=image_id,
                user_id=user_id,
                image_path="/fake/hist.jpg",
                filename="hist.jpg",
                method="ASTAP",
                attempt_order=1,
                status="TIMEOUT",
            )
        )
        db.session.commit()

    resp = client.get(f"/gallery/details/{image_id}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # Rótulo PT visível como fallback + chave de tradução no atributo.
    assert 'data-i18n="solve_status_timeout">TIMEOUT</mark>' in body
