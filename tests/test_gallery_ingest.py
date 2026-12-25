# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos ramos defensivos e de fronteira de ``app/gallery/ingest.py``.

Cobre: limpeza de parciais, parser de datas FITS, extração de metadados com
falhas, caminhos de destino únicos, remoção segura de originais e os limites
de ingestão (pasta inexistente, limite, ficheiros ignorados, duplicados por
nome, commits parciais e espaço em disco insuficiente).
"""

import os
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from app import db
from app.gallery import ingest as ingest_mod
from app.gallery.ingest import (
    InsufficientSpaceError,
    _parse_fits_datetime,
    _remove_original_safely,
    _rollback_pending_destinations,
    cleanup_partials,
    extract_exif_metadata,
    extract_fits_metadata,
    ingest_seestar_folder,
    unique_destination_path,
)
from app.models import GalleryImage, User


def _create_user(username):
    user = User(username=username, email=f"{username}@example.com")
    user.set_password("password123")
    db.session.add(user)
    db.session.commit()
    return user


# -- _parse_fits_datetime ---------------------------------------------------------


def test_parse_fits_datetime_invalida_devolve_none():
    """Um texto irconvertível devolve None em vez de rebentar."""
    assert _parse_fits_datetime("não-é-uma-data") is None
    assert _parse_fits_datetime("") is None
    assert _parse_fits_datetime(None) is None


def test_parse_fits_datetime_com_fuso_converte_para_utc():
    """Datas com fuso são convertidas para UTC e devolvidas como naive."""
    parsed = _parse_fits_datetime("2026-12-05T02:15:12+02:00")
    assert parsed is not None
    assert parsed.tzinfo is None
    assert parsed.hour == 0  # 02:15+02:00 → 00:15 UTC


def test_parse_fits_datetime_separa_espaco_por_t():
    """O separador ' ' entre data e hora é normalizado para 'T'."""
    parsed = _parse_fits_datetime("2026-12-05 00:15:12")
    assert parsed is not None
    assert parsed.hour == 0


# -- extract_fits_metadata (ramo de falha) -----------------------------------------


def test_extract_fits_metadata_ficheiro_ilegivel_devolve_vazio(tmp_path):
    """Um ficheiro que não é FITS devolve metadados vazios sem exceção."""
    bad = tmp_path / "lixo.fits"
    bad.write_bytes(b"isto nao e um fits")
    metadata = extract_fits_metadata(str(bad))
    assert metadata == {
        "target_name": None,
        "exposure_time": None,
        "gain": None,
        "captured_at": None,
    }


# -- extract_exif_metadata (ramos defensivos) ---------------------------------------


def test_extract_exif_exposicao_invalida_e_ignorada(tmp_path):
    """Exposição não numérica (ValueError) é ignorada sem rebentar."""
    from unittest.mock import MagicMock
    from unittest.mock import patch as _patch

    from PIL import Image

    img = Image.new("RGB", (16, 16))
    exif = img.getexif()
    exif[270] = "M42"
    exif_ifd = exif.get_ifd(0x8769)
    # Injeta directamente um tuplo inválido (não gravável em ficheiro).
    exif_ifd[33434] = ("abc", 1)  # float("abc") → ValueError

    fake_img = MagicMock()
    fake_img.getexif.return_value = exif
    fake_img.__enter__ = lambda self: fake_img
    fake_img.__exit__ = lambda *args: False

    with _patch("PIL.Image.open", return_value=fake_img):
        metadata = extract_exif_metadata(str(tmp_path / "exp_ruim.jpg"))
    assert metadata["target_name"] == "M42"
    assert metadata["exposure_time"] is None


def test_extract_exif_iso_em_tuplo_e_ganho_invalido(tmp_path):
    """ISO gravado como tuplo usa o primeiro elemento; ISO inválido é ignorado."""
    from PIL import Image

    img = Image.new("RGB", (16, 16))
    exif = img.getexif()
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[34855] = (160, 320)  # tuplo → usa 160
    jpg = tmp_path / "iso_tuplo.jpg"
    img.save(jpg, exif=exif.tobytes())

    metadata = extract_exif_metadata(str(jpg))
    assert metadata["gain"] == 160


def test_extract_exif_data_original_formato_invalido_e_ignorada(tmp_path):
    """Uma data em formato desconhecido não é convertida (captured_at None)."""
    from PIL import Image

    img = Image.new("RGB", (16, 16))
    exif = img.getexif()
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[36867] = "2026/12/05 00:15:12"  # formato não suportado
    jpg = tmp_path / "data_rua.jpg"
    img.save(jpg, exif=exif.tobytes())

    metadata = extract_exif_metadata(str(jpg))
    assert metadata["captured_at"] is None


def test_extract_exif_get_ifd_falha_usa_vazio(tmp_path):
    """Se ``get_ifd`` falhar, a extração prossegue com um IFD vazio."""
    from unittest.mock import MagicMock

    from app.gallery import ingest as mod

    fake_img = MagicMock()
    fake_exif = MagicMock()
    fake_exif.get.return_value = None  # sem ImageDescription
    fake_exif.get_ifd.side_effect = KeyError("sem IFD")
    fake_img.getexif.return_value = fake_exif
    fake_img.__enter__ = lambda self: fake_img
    fake_img.__exit__ = lambda *args: False

    with (
        patch.object(mod, "Image", create=True)
        if hasattr(mod, "Image")
        else patch("PIL.Image.open", return_value=fake_img)
    ):
        with patch("PIL.Image.open", return_value=fake_img):
            metadata = extract_exif_metadata(str(tmp_path / "x.jpg"))
    assert metadata["target_name"] is None


# -- cleanup_partials ----------------------------------------------------------------


def test_cleanup_partials_pasta_inexistente_devolve_zero(tmp_path):
    """Uma pasta que não existe devolve 0 sem exceção."""
    assert cleanup_partials(str(tmp_path / "nao_existe")) == 0


def test_cleanup_partials_remove_apenas_os_antigos(tmp_path):
    """Só remove parciais mais velhos que o limiar; os recentes ficam."""
    old = tmp_path / "antigo.part"
    old.write_bytes(b"x")
    antigo = time.time() - 3600  # 1 hora atrás
    os.utime(old, (antigo, antigo))
    recente = tmp_path / "recente.part"
    recente.write_bytes(b"x")

    removed = cleanup_partials(str(tmp_path), older_than_minutes=10)
    assert removed == 1
    assert not old.exists()
    assert recente.exists()


def test_cleanup_partials_falha_ao_remover_e_ignorada(tmp_path):
    """Um OSError ao remover um parcial é registado e ignorado."""
    part = tmp_path / "bloqueado.part"
    part.write_bytes(b"x")
    antigo = time.time() - 3600
    os.utime(part, (antigo, antigo))

    with patch.object(Path, "unlink", side_effect=OSError("sem permissão")):
        removed = cleanup_partials(str(tmp_path), older_than_minutes=10)
    assert removed == 0  # não foi contabilizado porque falhou


# -- unique_destination_path ---------------------------------------------------------


def test_unique_destination_path_nome_vazio_usa_imagem(app):
    """Um nome vazio ou '.'/'..' é substituído por 'imagem'."""
    with app.app_context():
        destino = unique_destination_path(Path("/tmp"), "")
        assert destino.name == "imagem"
        destino2 = unique_destination_path(Path("/tmp"), "..")
        assert destino2.name == "imagem"


def test_unique_destination_path_evita_colisoes_no_disco_e_na_bd(app, tmp_path):
    """Colisões no disco e na BD geram sufixos numéricos."""
    with app.app_context():
        existente = tmp_path / "foto.jpg"
        existente.write_bytes(b"x")
        destino = unique_destination_path(tmp_path, "foto.jpg")
        assert destino.name == "foto_1.jpg"


# -- _remove_original_safely / _rollback_pending_destinations ------------------------


def test_remove_original_safely_ignora_fonte_dentro_dos_uploads(tmp_path):
    """Nunca remove um ficheiro que esteja dentro da pasta de uploads."""
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    dentro = upload_dir / "dentro.jpg"
    dentro.write_bytes(b"x")
    _remove_original_safely(dentro, upload_dir)
    assert dentro.exists()  # não foi removido


def test_remove_original_safely_falha_e_ignorada(tmp_path):
    """Um OSError na remoção é registado e ignorado."""
    fora = tmp_path / "fora.jpg"
    fora.write_bytes(b"x")
    with patch.object(Path, "unlink", side_effect=OSError("sem permissão")):
        _remove_original_safely(fora, tmp_path / "uploads")  # não rebenta


def test_rollback_pending_destinations_falha_e_ignorada(tmp_path):
    """Um OSError ao limpar uma cópia não confirmada é ignorado."""
    destino = tmp_path / "copia.jpg"
    destino.write_bytes(b"x")
    with patch.object(Path, "unlink", side_effect=OSError("sem permissão")):
        _rollback_pending_destinations([(tmp_path / "orig.jpg", destino)])  # não rebenta


# -- ingest_seestar_folder (ramos de fronteira) ---------------------------------------


def test_ingest_pasta_inexistente_devolve_zero(app, tmp_path):
    """Uma pasta de origem que não existe devolve 0."""
    user = _create_user("ingest_ausente")
    count = ingest_seestar_folder(str(tmp_path / "nao_existe"), user.id, upload_dir=tmp_path / "up")
    assert count == 0


def test_ingest_ignora_subpastas_e_extensoes_nao_suportadas(app, tmp_path):
    """Subpastas e ficheiros com extensão não suportada são ignorados."""
    user = _create_user("ingest_filtros")
    origem = tmp_path / "seestar"
    origem.mkdir()
    (origem / "subpasta").mkdir()
    (origem / "notas.txt").write_bytes(b"texto")
    (origem / "valida.jpg").write_bytes(b"imagem")
    up = tmp_path / "up"

    count = ingest_seestar_folder(str(origem), user.id, upload_dir=up)
    assert count == 1
    assert GalleryImage.query.filter_by(user_id=user.id).count() == 1


def test_ingest_limite_respeitado(app, tmp_path):
    """O parâmetro ``limit`` interrompe a importação após N ficheiros."""
    user = _create_user("ingest_limite")
    origem = tmp_path / "seestar"
    origem.mkdir()
    for i in range(5):
        (origem / f"img_{i}.jpg").write_bytes(f"imagem{i}".encode())
    up = tmp_path / "up"

    count = ingest_seestar_folder(str(origem), user.id, limit=2, upload_dir=up)
    assert count == 2


def test_ingest_duplicado_por_nome_e_saltado(app, tmp_path):
    """Um ficheiro cujo nome já existe na BD do utilizador é ignorado."""
    user = _create_user("ingest_dup_nome")
    up = tmp_path / "up"
    up.mkdir()
    # Regista na BD um nome que vai colidir.
    db.session.add(
        GalleryImage(
            filename="repetida.jpg",
            title="repetida",
            filepath=str(up / "repetida.jpg"),
            user_id=user.id,
            sha256="outrohash",
            file_size=1,
            upload_status="pending",
        )
    )
    db.session.commit()

    origem = tmp_path / "seestar"
    origem.mkdir()
    (origem / "repetida.jpg").write_bytes(b"imagem")
    count = ingest_seestar_folder(str(origem), user.id, upload_dir=up)
    assert count == 0


def test_ingest_dedupe_por_sha256_ignora_conteudo_igual(app, tmp_path):
    """Conteúdo já importado (mesmo sha256) não é duplicado."""
    import hashlib

    user = _create_user("ingest_sha")
    up = tmp_path / "up"
    up.mkdir()
    conteudo = b"conteudo duplicado"
    sha = hashlib.sha256(conteudo).hexdigest()
    db.session.add(
        GalleryImage(
            filename="outra.jpg",
            title="outra",
            filepath=str(up / "outra.jpg"),
            user_id=user.id,
            sha256=sha,
            file_size=len(conteudo),
            upload_status="pending",
        )
    )
    db.session.commit()

    origem = tmp_path / "seestar"
    origem.mkdir()
    (origem / "nova.jpg").write_bytes(conteudo)
    count = ingest_seestar_folder(str(origem), user.id, upload_dir=up)
    assert count == 0


def test_ingest_commite_lotes_de_dez_e_remove_originais(app, tmp_path):
    """Com 11 ficheiros, o lote de 10 é commitado e os originais removidos."""
    user = _create_user("ingest_lote10")
    origem = tmp_path / "seestar"
    origem.mkdir()
    ficheiros = []
    for i in range(11):
        f = origem / f"lote_{i:02d}.jpg"
        f.write_bytes(f"imagem{i}".encode())
        ficheiros.append(f)
    up = tmp_path / "up"

    count = ingest_seestar_folder(str(origem), user.id, upload_dir=up)
    assert count == 11
    assert GalleryImage.query.filter_by(user_id=user.id).count() == 11
    # Todos os originais foram removidos após commit.
    assert all(not f.exists() for f in ficheiros)


def test_ingest_espaco_insuficiente_durante_importacao(app, tmp_path, monkeypatch):
    """Se o espaço ficar abaixo do mínimo no meio da importação, aborta."""
    user = _create_user("ingest_sem_espaco")
    origem = tmp_path / "seestar"
    origem.mkdir()
    (origem / "a.jpg").write_bytes(b"imagem")
    up = tmp_path / "up"

    # Primeira verificação (pré-importação) passa; a segunda (por ficheiro) falha.
    chamadas = {"n": 0}

    def fake_free(_path):
        chamadas["n"] += 1
        return 100.0 if chamadas["n"] == 1 else 0.0

    monkeypatch.setattr(ingest_mod, "free_space_gb", fake_free)
    # ``get_min_free_gb`` é importado dentro da função: patch no módulo de origem.
    monkeypatch.setattr("app.utils.get_min_free_gb", lambda: 1.0)

    with pytest.raises(InsufficientSpaceError):
        ingest_seestar_folder(str(origem), user.id, upload_dir=up)


def test_ingest_collect_ids_recolhe_ids(app, tmp_path):
    """``collect_ids`` recebe os IDs das imagens importadas."""
    user = _create_user("ingest_ids")
    origem = tmp_path / "seestar"
    origem.mkdir()
    (origem / "alvo.jpg").write_bytes(b"imagem")
    up = tmp_path / "up"

    ids: list[int] = []
    count = ingest_seestar_folder(str(origem), user.id, upload_dir=up, collect_ids=ids)
    assert count == 1
    assert len(ids) == 1
    img = db.session.get(GalleryImage, ids[0])
    assert img is not None
    assert img.user_id == user.id


def test_ingest_data_captura_recurso_para_mtime(app, tmp_path):
    """Sem metadados de data, usa o mtime do ficheiro original."""
    user = _create_user("ingest_mtime")
    origem = tmp_path / "seestar"
    origem.mkdir()
    f = origem / "sem_data.fits"
    f.write_bytes(b"nao e fits mas tem extensao fits")
    mtime = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    os.utime(f, (mtime.timestamp(), mtime.timestamp()))
    up = tmp_path / "up"

    count = ingest_seestar_folder(str(origem), user.id, upload_dir=up)
    assert count == 1
    img = GalleryImage.query.filter_by(user_id=user.id).one()
    assert img.captured_at is not None
    assert img.captured_at.year == 2026


def test_ingest_espaco_insuficiente_antes_de_importar(app, tmp_path, monkeypatch):
    """Disco abaixo do mínimo antes da cópia aborta com InsufficientSpaceError."""
    user = _create_user("ingest_sem_espaco_antes")
    origem = tmp_path / "seestar"
    origem.mkdir()
    (origem / "a.jpg").write_bytes(b"imagem")
    monkeypatch.setattr(ingest_mod, "free_space_gb", lambda _p: 0.0)
    monkeypatch.setattr("app.utils.get_min_free_gb", lambda: 1.0)
    with pytest.raises(InsufficientSpaceError, match="insuficiente"):
        ingest_seestar_folder(str(origem), user.id, upload_dir=tmp_path / "up")


def test_ingest_hash_divergente_aborta_ficheiro(app, tmp_path):
    """Cópia com hash divergente é eliminada e o ficheiro é ignorado."""
    user = _create_user("ingest_hash_ruim")
    origem = tmp_path / "seestar"
    origem.mkdir()
    (origem / "a.jpg").write_bytes(b"imagem")
    up = tmp_path / "up"

    with patch.object(ingest_mod, "_copy_and_fsync", return_value=("hasherrado", 999)):
        count = ingest_seestar_folder(str(origem), user.id, upload_dir=up)
    assert count == 0
    assert GalleryImage.query.filter_by(user_id=user.id).count() == 0
    # A cópia divergente foi removida do directório de destino.
    assert not (up / "a.jpg").exists()


def test_extract_exif_iso_invalido_e_ignorada(tmp_path):
    """Um ISO não numérico é ignorado sem rebentar a extração."""
    from unittest.mock import MagicMock
    from unittest.mock import patch as _patch

    from PIL import Image

    img = Image.new("RGB", (16, 16))
    exif = img.getexif()
    exif[270] = "M42"  # tag de topo: evita a saída antecipada "sem EXIF"
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[34855] = "abc"  # float("abc") → ValueError

    fake_img = MagicMock()
    fake_img.getexif.return_value = exif
    fake_img.__enter__ = lambda self: fake_img
    fake_img.__exit__ = lambda *args: False

    with _patch("PIL.Image.open", return_value=fake_img):
        metadata = extract_exif_metadata(str(tmp_path / "iso_ruim.jpg"))
    assert metadata["gain"] is None


def test_fsync_dir_sem_permissao_e_ignorada(tmp_path):
    """Se ``os.open`` falhar (ex.: Windows), o fsync do directório é ignorado."""
    with patch("os.open", side_effect=OSError("permissões negadas")):
        ingest_mod._fsync_dir(tmp_path)  # não rebenta
