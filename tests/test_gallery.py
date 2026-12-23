# SPDX-License-Identifier: GPL-2.0-only
import io
from datetime import datetime

from app import db
from app.models import GalleryImage, User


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
