# SPDX-License-Identifier: GPL-2.0-only
"""Testes das pré-visualizações FITS/TIFF da galeria.

Cobre ``app/gallery/thumbs.py`` (geração de miniaturas JPEG com stretch
percentil, cache em ``thumbs/<id>.jpg``, degradação graciosa) e a rota
``/gallery/thumb/<id>`` (dono obrigatório, fallback para o original). Os
FITS sintéticos usam astropy (já dependência do projeto via ingest).
"""

import numpy as np
from astropy.io import fits
from PIL import Image

from app import db
from app.gallery import thumbs as thumbs_module
from app.models import GalleryImage, User


def _create_user(app, username, email, password="password123"):
    """Helper para criar um utilizador na base de testes."""
    with app.app_context():
        user = User(username=username, email=email)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user.id


def _create_fits(path, *, shape=(64, 64), dtype=np.uint16, fill=1000):
    """Cria um FITS sintético com uma região brilhante pequena.

    Dados quase uniformes exercitam o caminho degenerado do stretch
    (percentis iguais → recorre a min/max).
    """
    data = np.full(shape, fill, dtype=dtype)
    if len(shape) == 2:
        data[shape[0] // 2 : shape[0] // 2 + 4, shape[1] // 2 : shape[1] // 2 + 4] = 60000
    else:
        data[:, shape[1] // 2 : shape[1] // 2 + 4, shape[2] // 2 : shape[2] // 2 + 4] = 60000
    fits.PrimaryHDU(data).writeto(str(path), overwrite=True)
    return path


def _create_image(app, user_id, filepath, filename=None):
    """Regista uma GalleryImage apontando para ``filepath``."""
    from pathlib import Path

    with app.app_context():
        image = GalleryImage(
            filename=filename or Path(str(filepath)).name,
            title="Teste",
            filepath=str(filepath),
            user_id=user_id,
        )
        db.session.add(image)
        db.session.commit()
        return image.id


def _upload_setup(monkeypatch, tmp_path):
    """Isola a pasta de uploads e devolve o diretório."""
    import app.gallery.routes as gallery_routes

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(gallery_routes, "get_gallery_upload_dir", lambda: upload_dir)
    return upload_dir


# ---------------------------------------------------------------------------
# ensure_thumbnail (unidades)
# ---------------------------------------------------------------------------


def test_ensure_thumbnail_fits_gera_jpeg(app, tmp_path):
    """Um FITS gera miniatura JPEG válida, limitada a 480 px."""
    fits_path = _create_fits(tmp_path / "captura.fits")
    user_id = _create_user(app, "thumb_user", "thumb@example.com")
    image_id = _create_image(app, user_id, fits_path)

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        thumb = thumbs_module.ensure_thumbnail(image, tmp_path)

    assert thumb is not None
    assert thumb.is_file()
    assert thumb.name == f"{image_id}.jpg"
    assert thumb.read_bytes()[:2] == b"\xff\xd8"  # magic JPEG
    with Image.open(thumb) as img:
        assert max(img.size) <= thumbs_module.THUMB_MAX_PX


def test_ensure_thumbnail_fits_rgb(app, tmp_path):
    """FITS RGB (3, H, W) também gera miniatura (modo RGB do Pillow)."""
    fits_path = _create_fits(tmp_path / "rgb.fits", shape=(3, 32, 32))
    user_id = _create_user(app, "thumb_rgb", "thumb_rgb@example.com")
    image_id = _create_image(app, user_id, fits_path)

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        thumb = thumbs_module.ensure_thumbnail(image, tmp_path)

    assert thumb is not None and thumb.is_file()
    with Image.open(thumb) as img:
        assert img.mode == "RGB"


def test_ensure_thumbnail_cache_reutilizado_sem_regerar(app, tmp_path, monkeypatch):
    """A segunda chamada usa o cache: o render não volta a executar."""
    fits_path = _create_fits(tmp_path / "cache.fits")
    user_id = _create_user(app, "cache_user", "cache@example.com")
    image_id = _create_image(app, user_id, fits_path)

    calls = {"n": 0}
    real_render = thumbs_module._render_fits_thumb

    def _counting_render(source, dest):
        calls["n"] += 1
        return real_render(source, dest)

    monkeypatch.setattr(thumbs_module, "_render_fits_thumb", _counting_render)

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        first = thumbs_module.ensure_thumbnail(image, tmp_path)
        second = thumbs_module.ensure_thumbnail(image, tmp_path)

    assert first == second
    assert calls["n"] == 1


def test_ensure_thumbnail_formato_browser_devolve_none(app, tmp_path):
    """JPEG/PNG/GIF/WebP não precisam de miniatura: a rota serve o original."""
    jpg = tmp_path / "foto.jpg"
    jpg.write_bytes(b"\xff\xd8\xff\xe0original")
    user_id = _create_user(app, "browser_user", "browser@example.com")
    image_id = _create_image(app, user_id, jpg)

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        assert thumbs_module.ensure_thumbnail(image, tmp_path) is None


def test_ensure_thumbnail_origem_ausente_devolve_none(app, tmp_path):
    """Se o ficheiro original desapareceu, não há miniatura nem falha."""
    user_id = _create_user(app, "missing_user", "missing@example.com")
    image_id = _create_image(app, user_id, tmp_path / "nao_existe.fits")

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        assert thumbs_module.ensure_thumbnail(image, tmp_path) is None


def test_ensure_thumbnail_fits_corrompido_devolve_none(app, tmp_path):
    """FITS ilegível degrada graciosamente para None (rota usa o original)."""
    corrupt = tmp_path / "corrompido.fits"
    corrupt.write_bytes(b"isto nao e um FITS")
    user_id = _create_user(app, "corrupt_user", "corrupt@example.com")
    image_id = _create_image(app, user_id, corrupt)

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        assert thumbs_module.ensure_thumbnail(image, tmp_path) is None


def test_ensure_thumbnail_tiff_via_pillow(app, tmp_path):
    """TIFF é processado só com Pillow (sem astropy)."""
    tiff = tmp_path / "captura.tif"
    Image.new("RGB", (64, 48), (10, 20, 30)).save(tiff)
    user_id = _create_user(app, "tiff_user", "tiff@example.com")
    image_id = _create_image(app, user_id, tiff)

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        thumb = thumbs_module.ensure_thumbnail(image, tmp_path)

    assert thumb is not None and thumb.is_file()
    with Image.open(thumb) as img:
        assert img.mode == "RGB"


def test_ensure_thumbnail_origem_relativo_fora_dos_uploads_devolve_none(app, tmp_path):
    """filepath relativo resolvido para fora da pasta de uploads → None."""
    # O FITS existe, mas fora da "pasta de uploads" (tmp_path/fora): a
    # resolução relativa (tmp_path/relativo.fits) não encontra ficheiro.
    fora = tmp_path / "fora"
    fora.mkdir()
    _create_fits(fora / "relativo.fits")
    user_id = _create_user(app, "rel_user", "rel@example.com")
    image_id = _create_image(app, user_id, "relativo.fits")

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        assert thumbs_module.ensure_thumbnail(image, tmp_path) is None


def test_ensure_thumbnail_origem_relativo_valido(app, tmp_path):
    """Com o ficheiro dentro de uploads, o caminho relativo gera miniatura."""
    fits_path = tmp_path / "dentro.fits"
    _create_fits(fits_path)
    user_id = _create_user(app, "rel2_user", "rel2@example.com")
    image_id = _create_image(app, user_id, "dentro.fits")

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        thumb = thumbs_module.ensure_thumbnail(image, tmp_path)

    assert thumb is not None and thumb.is_file()


def test_downsample_arrays_grandes():
    """Arrays acima do limite são amostrados mantendo a estrutura."""
    pequeno = np.zeros((10, 10), dtype=np.uint16)
    assert thumbs_module._downsample(pequeno, 1000).shape == (10, 10)

    grande_2d = np.zeros((100, 100), dtype=np.uint16)  # 10000 > 1000
    resultado = thumbs_module._downsample(grande_2d, 1000)
    assert resultado.shape[0] < 100 and resultado.shape[1] < 100

    grande_3d = np.zeros((3, 100, 100), dtype=np.uint16)  # 30000 > 1000
    resultado_3d = thumbs_module._downsample(grande_3d, 1000)
    assert resultado_3d.shape[0] == 3  # canais preservados
    assert resultado_3d.shape[1] < 100


# ---------------------------------------------------------------------------
# Rota /gallery/thumb/<id>
# ---------------------------------------------------------------------------


def test_route_thumb_serve_jpeg_para_fits(client, app, tmp_path, monkeypatch):
    """O dono recebe a miniatura JPEG (não o FITS cru)."""
    upload_dir = _upload_setup(monkeypatch, tmp_path)
    fits_path = _create_fits(upload_dir / "captura.fits")
    user_id = _create_user(app, "route_user", "route@example.com")
    client.post("/auth/login", data={"username": "route_user", "password": "password123"})
    image_id = _create_image(app, user_id, fits_path)

    resp = client.get(f"/gallery/thumb/{image_id}")
    assert resp.status_code == 200
    assert resp.mimetype == "image/jpeg"
    assert resp.data[:2] == b"\xff\xd8"


def _lookup_id(app, username):
    with app.app_context():
        user = User.query.filter_by(username=username).first()
        assert user is not None
        return user.id


def test_route_thumb_outro_utilizador_recebe_403(client, app, tmp_path, monkeypatch):
    """A miniatura de outro utilizador é protegida (403)."""
    upload_dir = _upload_setup(monkeypatch, tmp_path)
    fits_path = _create_fits(upload_dir / "privada.fits")
    _create_user(app, "dono", "dono@example.com")
    _create_user(app, "intruso", "intruso@example.com")
    image_id = _create_image(app, _lookup_id(app, "dono"), fits_path)
    client.post("/auth/login", data={"username": "intruso", "password": "password123"})

    resp = client.get(f"/gallery/thumb/{image_id}")
    assert resp.status_code == 403


def test_route_thumb_formato_browser_serve_original(client, app, tmp_path, monkeypatch):
    """JPEG nativo é servido sem geração de miniatura."""
    upload_dir = _upload_setup(monkeypatch, tmp_path)
    jpg = upload_dir / "foto.jpg"
    original = b"\xff\xd8\xff\xe0jpeg-original"
    jpg.write_bytes(original)
    user_id = _create_user(app, "native_user", "native@example.com")
    client.post("/auth/login", data={"username": "native_user", "password": "password123"})
    image_id = _create_image(app, user_id, jpg)

    resp = client.get(f"/gallery/thumb/{image_id}")
    assert resp.status_code == 200
    assert resp.data == original


def test_route_thumb_fits_corrompido_cai_para_original(client, app, tmp_path, monkeypatch):
    """Falha na geração não quebra a página: serve o ficheiro original."""
    upload_dir = _upload_setup(monkeypatch, tmp_path)
    corrupt = upload_dir / "corrompido.fits"
    corrupt.write_bytes(b"lixo")
    user_id = _create_user(app, "fallback_user", "fallback@example.com")
    client.post("/auth/login", data={"username": "fallback_user", "password": "password123"})
    image_id = _create_image(app, user_id, corrupt)

    resp = client.get(f"/gallery/thumb/{image_id}")
    assert resp.status_code == 200
    assert resp.data == b"lixo"


def test_route_thumb_anonimo_redirecionado(client, app, tmp_path, monkeypatch):
    """Sem sessão, a rota exige login (302 para o login)."""
    _upload_setup(monkeypatch, tmp_path)
    resp = client.get("/gallery/thumb/1")
    assert resp.status_code in (302, 401)


def test_remove_image_file_remove_miniatura(client, app, tmp_path, monkeypatch):
    """Eliminar a imagem também remove a miniatura em cache."""
    upload_dir = _upload_setup(monkeypatch, tmp_path)
    fits_path = _create_fits(upload_dir / "apagar.fits")
    user_id = _create_user(app, "del_user", "del@example.com")
    image_id = _create_image(app, user_id, fits_path)

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        thumb = thumbs_module.ensure_thumbnail(image, upload_dir)
        assert thumb is not None and thumb.is_file()

        import app.gallery.routes as gallery_routes

        gallery_routes._remove_image_file(image)
        db.session.delete(image)
        db.session.commit()

        assert not thumb.is_file()
        assert not fits_path.is_file()


def test_ensure_thumbnail_cache_sobrevive_ao_purge(app, tmp_path):
    """Após o purge local (origem ausente), a miniatura em cache mantém-se."""
    fits_path = _create_fits(tmp_path / "purge.fits")
    user_id = _create_user(app, "purge_user", "purge@example.com")
    image_id = _create_image(app, user_id, fits_path)

    with app.app_context():
        image = GalleryImage.query.get(image_id)
        assert image is not None
        thumb = thumbs_module.ensure_thumbnail(image, tmp_path)
        assert thumb is not None and thumb.is_file()

        # Simula a Fase C do backup: o ficheiro original é eliminado.
        fits_path.unlink()
        cached = thumbs_module.ensure_thumbnail(image, tmp_path)

    assert cached is not None and cached.is_file()
    assert cached == thumb


def test_route_thumb_placeholder_quando_origem_ausente_sem_cache(
    client, app, tmp_path, monkeypatch
):
    """Imagem purgada sem miniatura em cache: placeholder estático, não 404."""
    upload_dir = _upload_setup(monkeypatch, tmp_path)
    user_id = _create_user(app, "ph_user", "ph@example.com")
    client.post("/auth/login", data={"username": "ph_user", "password": "password123"})
    image_id = _create_image(app, user_id, upload_dir / "sumido.fits")  # nunca existiu

    resp = client.get(f"/gallery/thumb/{image_id}")
    assert resp.status_code == 200
    assert resp.mimetype == "image/jpeg"
    assert resp.data[:2] == b"\xff\xd8"
    # É mesmo o placeholder estático (bytes idênticos ao ficheiro servido).
    import pathlib

    placeholder = pathlib.Path(app.static_folder) / "img" / "no-preview.jpg"
    assert placeholder.is_file()
    assert resp.data == placeholder.read_bytes()


def test_route_thumb_placeholder_para_formato_browser_purgado(client, app, tmp_path, monkeypatch):
    """JPEG cujo original desapareceu também recebe o placeholder."""
    upload_dir = _upload_setup(monkeypatch, tmp_path)
    user_id = _create_user(app, "ph2_user", "ph2@example.com")
    client.post("/auth/login", data={"username": "ph2_user", "password": "password123"})
    image_id = _create_image(app, user_id, upload_dir / "sumido.jpg")  # nunca existiu

    resp = client.get(f"/gallery/thumb/{image_id}")
    assert resp.status_code == 200
    assert resp.data[:2] == b"\xff\xd8"
