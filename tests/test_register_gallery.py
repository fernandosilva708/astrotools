# SPDX-License-Identifier: GPL-2.0-only
"""Testes do registo de ficheiros já presentes na pasta da galeria.

Cobre ``app/gallery/register.py`` (CLI ``scripts/register-gallery.py``):
ficheiros copiados manualmente para a pasta de uploads ficam invisíveis na
galeria e fora do pipeline de backup até serem registados.
"""

import hashlib

import pytest

from app import db
from app.gallery.register import register_existing_images
from app.models import GalleryImage, User


@pytest.fixture
def user(app):
    with app.app_context():
        u = User(username="registo_user", email="registo@example.com")
        u.set_password("password123")
        db.session.add(u)
        db.session.commit()
        return u.id


def _make_file(tmp_path, name, content=b"FITSDUMMY"):
    ficheiro = tmp_path / name
    ficheiro.write_bytes(content)
    return ficheiro


def test_regista_ficheiros_novos(app, tmp_path, user):
    _make_file(tmp_path, "alvo_a.fit", b"AAA")
    _make_file(tmp_path, "alvo_b.jpg", b"BBB")

    with app.app_context():
        summary = register_existing_images(folder=tmp_path, user_id=user)

    assert summary["registered"] == 2
    assert summary["scanned"] == 2
    assert summary["skipped_exists"] == 0
    assert summary["skipped_duplicate"] == 0
    with app.app_context():
        imagens = GalleryImage.query.order_by(GalleryImage.filename).all()
        assert [i.filename for i in imagens] == ["alvo_a.fit", "alvo_b.jpg"]
        assert all(i.upload_status == "pending" for i in imagens)
        # sha256 corresponde ao conteúdo real do ficheiro
        assert imagens[0].sha256 == hashlib.sha256(b"AAA").hexdigest()
        assert imagens[0].file_size == 3


def test_nao_regista_duas_vezes_o_mesmo_ficheiro(app, tmp_path, user):
    _make_file(tmp_path, "alvo.fit", b"XXX")

    with app.app_context():
        primeiro = register_existing_images(folder=tmp_path, user_id=user)
        segundo = register_existing_images(folder=tmp_path, user_id=user)

    assert primeiro["registered"] == 1
    assert segundo["registered"] == 0
    assert segundo["skipped_exists"] == 1
    with app.app_context():
        assert GalleryImage.query.count() == 1


def test_deduplica_por_conteudo_sha256(app, tmp_path, user):
    # Mesmo conteúdo, nomes diferentes: o segundo é duplicado por conteúdo.
    _make_file(tmp_path, "copia_1.fit", b"IGUAL")
    _make_file(tmp_path, "copia_2.fit", b"IGUAL")

    with app.app_context():
        summary = register_existing_images(folder=tmp_path, user_id=user)

    assert summary["registered"] == 1
    assert summary["skipped_duplicate"] == 1
    with app.app_context():
        assert GalleryImage.query.count() == 1


def test_ignora_subpasta_thumbs_e_auxiliares(app, tmp_path, user):
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    (thumbs / "2160.jpg").write_bytes(b"T")
    (tmp_path / "metadata.ini").write_text("[section]")
    (tmp_path / "coordenadas.wcs").write_text("WCS")
    (tmp_path / "escrita.part").write_bytes(b"P")
    _make_file(tmp_path, "real.fit", b"R")

    with app.app_context():
        summary = register_existing_images(folder=tmp_path, user_id=user)

    assert summary["registered"] == 1
    assert summary["scanned"] == 1  # só o .fit conta como candidato
    with app.app_context():
        assert GalleryImage.query.count() == 1


def test_dry_run_nao_escreve_na_bd(app, tmp_path, user):
    _make_file(tmp_path, "alvo.fit", b"ZZZ")

    with app.app_context():
        summary = register_existing_images(folder=tmp_path, user_id=user, dry_run=True)
        assert summary["registered"] == 1
        assert GalleryImage.query.count() == 0


def test_pasta_inexistente_falha(app, tmp_path, user):
    with app.app_context():
        with pytest.raises(FileNotFoundError):
            register_existing_images(folder=tmp_path / "nao_existe", user_id=user)


def test_sem_utilizadores_falha_com_mensagem(app, tmp_path):
    _make_file(tmp_path, "alvo.fit", b"Q")
    with app.app_context():
        with pytest.raises(ValueError, match="utilizadores"):
            register_existing_images(folder=tmp_path)


def test_sem_user_id_explicito_usa_primeiro_utilizador(app, tmp_path, user):
    _make_file(tmp_path, "alvo.fit", b"W")
    with app.app_context():
        summary = register_existing_images(folder=tmp_path)
        assert summary["registered"] == 1
        imagem = GalleryImage.query.one()
        assert imagem.user_id == user


def test_lote_grande_commite_parcialmente(app, tmp_path, user):
    # 25 ficheiros: o commit parcial a cada 10 não pode perder registos.
    for i in range(25):
        _make_file(tmp_path, f"lote_{i:02d}.fit", bytes([i]))
    with app.app_context():
        summary = register_existing_images(folder=tmp_path, user_id=user)
    assert summary["registered"] == 25
    with app.app_context():
        assert GalleryImage.query.count() == 25
