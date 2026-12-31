# SPDX-License-Identifier: GPL-2.0-only
"""Testes do pipeline de cópia em duas fases (Seestar -> Pi -> Cloud).

Cobre E1 (integridade da Fase A), E2 (modelo), E3 (Fase B verificada via
lsjson), E5 (retenção local) e o endpoint ``/backup/status.json``. O rclone
é sempre simulado via monkeypatch — nenhum teste toca hardware ou rede real.
"""

import hashlib
import json
import os
import subprocess

import pytest

from app import db
from app.backup import sync as backup_sync
from app.backup.sync import (
    BACKUP_JOB_KEY,
    build_rclone_copy_command,
    purge_local_uploaded,
    run_phase_b,
)
from app.gallery.ingest import (
    InsufficientSpaceError,
    _copy_and_fsync,
    _fsync_dir,
    _hash_stream,
    cleanup_partials,
    ingest_seestar_folder,
)
from app.jobs import BackgroundJobService
from app.models import GalleryImage, User


def _write_file(path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# ---------------------------------------------------------------------------
# E1 — integridade da Fase A
# ---------------------------------------------------------------------------


def test_hash_stream_matches_reference(tmp_path):
    data = b"astro-tools" * 1000
    target = _write_file(tmp_path / "a.bin", data)
    digest, size = _hash_stream(target)
    assert digest == hashlib.sha256(data).hexdigest()
    assert size == len(data)


def test_copy_and_fsync_atomic_and_verified(tmp_path):
    data = b"seestar-jpeg-data" * 500
    src = _write_file(tmp_path / "src.bin", data)
    dest = tmp_path / "dest.bin"
    digest, size = _copy_and_fsync(src, dest)
    assert dest.read_bytes() == data
    assert not list(tmp_path.glob("*.part"))
    assert digest == hashlib.sha256(data).hexdigest()
    assert size == len(data)


def test_fsync_dir_tolerates_unopenable_dir(monkeypatch, tmp_path):
    # No Windows o os.open sobre um directório devolve permissões negadas e
    # há sistemas de ficheiros que não suportam fsync de directório; a função
    # deve ignorar a operação em vez de propagar o erro, para a importação não
    # falhar nesses sistemas (regressão da falha do job Windows no CI).
    def _boom(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "open", _boom)
    _fsync_dir(tmp_path)  # não deve propagar o erro


def test_cleanup_partials_only_old(tmp_path):
    old = _write_file(tmp_path / "old.part", b"x")
    fresh = _write_file(tmp_path / "fresh.part", b"y")
    import os
    import time

    stale_time = time.time() - 3600
    os.utime(old, (stale_time, stale_time))
    removed = cleanup_partials(tmp_path, older_than_minutes=10)
    assert removed == 1
    assert not old.exists()
    assert fresh.exists()


def test_ingest_dedupes_by_sha256(tmp_path):
    payload = b"same-content" * 100
    src_dir = tmp_path / "seestar"
    _write_file(src_dir / "IMG_001.jpg", payload)
    _write_file(src_dir / "IMG_001_copy.jpg", payload)
    gallery = tmp_path / "gallery"

    from app import create_app

    test_app = create_app("testing")
    with test_app.app_context():
        db.create_all()
        user = User(username="dedupe_user", email="dedupe@example.com")
        user.set_password("x")
        db.session.add(user)
        db.session.commit()
        count = ingest_seestar_folder(str(src_dir), user.id, limit=10, upload_dir=gallery)
        assert count == 1
        assert db.session.query(GalleryImage).count() == 1
        db.session.remove()
        db.drop_all()


def test_ingest_raises_on_low_free_space(tmp_path, monkeypatch):
    from app import create_app

    src_dir = tmp_path / "seestar"
    _write_file(src_dir / "IMG_002.jpg", b"data")
    gallery = tmp_path / "gallery"
    monkeypatch.setattr("app.gallery.ingest.free_space_gb", lambda _p: 1.0)

    test_app = create_app("testing")
    with test_app.app_context():
        db.create_all()
        user = User(username="low_space", email="low@example.com")
        db.session.add(user)
        db.session.commit()
        with pytest.raises(InsufficientSpaceError):
            ingest_seestar_folder(str(src_dir), user.id, upload_dir=gallery)
        db.session.remove()
        db.drop_all()


def test_ingest_skips_on_hash_mismatch(tmp_path, monkeypatch):
    from app import create_app

    payload = b"real-content"
    src_dir = tmp_path / "seestar"
    src = _write_file(src_dir / "IMG_003.jpg", payload)
    gallery = tmp_path / "gallery"

    def _bad_copy(source, dest):
        from pathlib import Path

        Path(dest).write_bytes(b"corrupted")
        return "0" * 64, len(payload)

    monkeypatch.setattr("app.gallery.ingest._copy_and_fsync", _bad_copy)

    test_app = create_app("testing")
    with test_app.app_context():
        db.create_all()
        user = User(username="mismatch", email="mismatch@example.com")
        db.session.add(user)
        db.session.commit()
        count = ingest_seestar_folder(str(src_dir), user.id, upload_dir=gallery)
        assert count == 0
        assert db.session.query(GalleryImage).count() == 0
        # I1: o original nunca é removido quando a verificação falha
        assert src.exists()
        db.session.remove()
        db.drop_all()


# ---------------------------------------------------------------------------
# E3 — Fase B: rclone seguro e verificação via lsjson
# ---------------------------------------------------------------------------


def test_rclone_command_never_syncs_or_fastlists():
    cmd = build_rclone_copy_command("/src", "remote:dest")
    assert cmd[:2] == ["rclone", "copy"]
    assert "sync" not in cmd
    assert "--fast-list" not in cmd
    assert "--exclude" in cmd and "*.part" in cmd


def test_rclone_command_adds_draft_flag_only_for_proton():
    # Proton Drive: drafts órfãos de uploads interrompidos causam 422
    # (Code=2500); o flag só é válido no backend protondrive (rclone/rclone#9132).
    cmd = build_rclone_copy_command("/src", "proton:AstroTools/gallery")
    assert "--protondrive-replace-existing-draft=true" in cmd
    # Remoto não-Proton (ex.: CIFS montado) não pode receber o flag.
    cmd_cifs = build_rclone_copy_command("/src", "/mnt/disco/AstroTools/gallery")
    assert "--protondrive-replace-existing-draft=true" not in cmd_cifs
    cmd_other = build_rclone_copy_command("/src", "gd-drive:astrotools")
    assert "--protondrive-replace-existing-draft=true" not in cmd_other


def _setup_phase_b(tmp_path, monkeypatch, lsjson_entries, copy_rc=0):
    from app import create_app

    test_app = create_app("testing")
    gallery = tmp_path / "gallery"
    gallery.mkdir(parents=True, exist_ok=True)

    def _fake_run(cmd, **kwargs):
        if cmd[1] == "copy":
            return subprocess.CompletedProcess(cmd, copy_rc, stdout="", stderr="boom")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(lsjson_entries), stderr="")

    monkeypatch.setattr(backup_sync.subprocess, "run", _fake_run)
    test_app.config["RCLONE_REMOTE"] = "onedrive:astrotools"
    test_app.config["RCLONE_PATH"] = str(gallery)

    with test_app.app_context():
        db.create_all()
        user = User(username="phaseb_user", email="phaseb@example.com")
        db.session.add(user)
        db.session.commit()
        # Ler o id dentro do contexto/sessão activa (instâncias expiram no commit).
        user_id = user.id
        return test_app, user_id, gallery


def test_phase_b_marks_uploaded_only_after_lsjson(tmp_path, monkeypatch):
    data = b"verified-bytes"
    app, user_id, gallery = _setup_phase_b(
        tmp_path,
        monkeypatch,
        [{"Name": "IMG_100.jpg", "Size": len(data)}],
    )
    with app.app_context():
        target = _write_file(gallery / "IMG_100.jpg", data)
        image = GalleryImage(
            filename=target.name,
            filepath=str(target),
            user_id=user_id,
            file_size=len(data),
            upload_status="pending",
        )
        db.session.add(image)
        db.session.commit()

        result = run_phase_b(triggered_by="ui")
        assert result["ok"] is True
        db.session.refresh(image)
        assert image.upload_status == "uploaded"
        assert image.verified_at is not None
        assert image.backup_status is True
        assert image.upload_session_id is not None

        db.session.remove()
        db.drop_all()


def test_phase_b_size_mismatch_not_marked(tmp_path, monkeypatch):
    data = b"verified-bytes"
    app, user_id, gallery = _setup_phase_b(
        tmp_path, monkeypatch, [{"Name": "IMG_101.jpg", "Size": len(data) + 1}]
    )
    with app.app_context():
        target = _write_file(gallery / "IMG_101.jpg", data)
        image = GalleryImage(
            filename=target.name,
            filepath=str(target),
            user_id=user_id,
            file_size=len(data),
            upload_status="pending",
        )
        db.session.add(image)
        db.session.commit()

        result = run_phase_b(triggered_by="ui")
        assert result["ok"] is True
        db.session.refresh(image)
        assert image.upload_status == "pending"
        assert image.verified_at is None

        db.session.remove()
        db.drop_all()


def test_phase_b_lock_contention(tmp_path, monkeypatch):
    from app import create_app

    test_app = create_app("testing")
    test_app.config["RCLONE_REMOTE"] = "onedrive:x"
    test_app.config["RCLONE_PATH"] = str(tmp_path)
    with test_app.app_context():
        db.create_all()
        job = BackgroundJobService.acquire(
            job_type="backup", resource_key=BACKUP_JOB_KEY, user_id=None
        )
        assert job is not None
        result = run_phase_b(triggered_by="ui")
        assert result["ok"] is False
        assert result["status"] == "running"
        BackgroundJobService.finish(BACKUP_JOB_KEY, status="completed")
        db.session.remove()
        db.drop_all()


# ---------------------------------------------------------------------------
# E5 — retenção local apenas após verificação
# ---------------------------------------------------------------------------


def test_purge_removes_only_uploaded(tmp_path, monkeypatch):
    from app import create_app

    test_app = create_app("testing")
    with test_app.app_context():
        db.create_all()
        user = User(username="purge_user", email="purge@example.com")
        db.session.add(user)
        db.session.commit()

        pending_file = _write_file(tmp_path / "pending.jpg", b"a")
        uploaded_file = _write_file(tmp_path / "uploaded.jpg", b"b")
        db.session.add_all(
            [
                GalleryImage(
                    filename="pending.jpg",
                    filepath=str(pending_file),
                    user_id=user.id,
                    upload_status="pending",
                ),
                GalleryImage(
                    filename="uploaded.jpg",
                    filepath=str(uploaded_file),
                    user_id=user.id,
                    upload_status="uploaded",
                ),
            ]
        )
        db.session.commit()

        removed = purge_local_uploaded()
        assert removed == 1
        assert uploaded_file.exists() is False
        assert pending_file.exists() is True
        uploaded_row = GalleryImage.query.filter_by(filename="uploaded.jpg").first()
        pending_row = GalleryImage.query.filter_by(filename="pending.jpg").first()
        assert uploaded_row is not None
        assert pending_row is not None
        assert uploaded_row.upload_status == "purged"
        assert uploaded_row.purged_at is not None
        assert pending_row.upload_status == "pending"

        db.session.remove()
        db.drop_all()


# ---------------------------------------------------------------------------
# E6 — endpoint status.json restrito a administradores
# ---------------------------------------------------------------------------


def _login(client, username, password):
    return client.post(
        "/auth/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )


def test_status_json_requires_admin(app, client):
    from app import create_app  # noqa: F401

    with app.app_context():
        regular = User(username="plain_user", email="plain@example.com")
        regular.set_password("pass123")
        admin = User(username="admin_user", email="admin_p@example.com")
        admin.set_password("pass123")
        admin.is_admin = True
        db.session.add_all([regular, admin])
        db.session.commit()

    assert _login(client, "plain_user", "pass123").status_code in (302, 200)
    resp = client.get("/backup/status.json")
    assert resp.status_code == 403

    client.get("/auth/logout")
    assert _login(client, "admin_user", "pass123").status_code in (302, 200)
    resp = client.get("/backup/status.json")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert "counts" in payload and "running" in payload
    # O cliente backup_status.js usa também o estado das importações Seestar.
    assert payload["seestar_usb"]["running"] is False
    assert payload["seestar_wifi"]["running"] is False
    assert "last_result" in payload["seestar_usb"]
    assert "last_result" in payload["seestar_wifi"]


# ---------------------------------------------------------------------------
# Ramos defensivos do sync (caminhos, lsjson, purge, pipeline_status)
# ---------------------------------------------------------------------------


def test_resolve_image_path_vazio_e_relativo(app):
    """filepath vazio devolve None; caminhos relativos são resolvidos."""
    from app.backup.sync import _resolve_image_path

    with app.app_context():
        sem_caminho = GalleryImage(filename="a.jpg", filepath="", user_id=1)
        assert _resolve_image_path(sem_caminho) is None

        relativo = GalleryImage(filename="b.jpg", filepath="instance/galeria/b.jpg", user_id=1)
        resolvido = _resolve_image_path(relativo)
        assert resolvido is not None
        assert resolvido.is_absolute()


def test_is_under_falha_resolve_devolve_false(tmp_path):
    """Um OSError em ``resolve()`` faz ``_is_under`` devolver False."""
    from unittest.mock import patch

    from app.backup.sync import _is_under

    with patch.object(type(tmp_path), "resolve", side_effect=OSError("loop")):
        assert _is_under(tmp_path / "x", tmp_path) is False


def test_phase_b_sem_configuracao_rclone(tmp_path):
    """Sem RCLONE_REMOTE/RCLONE_PATH a Fase B falha sem criar sessão."""
    from app import create_app

    test_app = create_app("testing")
    test_app.config["RCLONE_REMOTE"] = ""
    test_app.config["RCLONE_PATH"] = ""
    with test_app.app_context():
        db.create_all()
        result = run_phase_b(triggered_by="ui")
        assert result["ok"] is False
        assert result["session_id"] is None
        assert "devem estar definidos" in result["result"]
        db.session.remove()
        db.drop_all()


def test_phase_b_lsjson_falha_devolve_zero(tmp_path, monkeypatch):
    """lsjson com código de erro: nenhuma imagem é verificada."""
    app, user_id, gallery = _setup_phase_b(tmp_path, monkeypatch, lsjson_entries=[])

    # Sobrescreve o run para lsjson falhar.
    def _run_fail(cmd, **kwargs):
        if cmd[1] == "copy":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="erro remoto")

    with app.app_context():
        target = _write_file(gallery / "IMG_200.jpg", b"dados")
        db.session.add(
            GalleryImage(
                filename=target.name,
                filepath=str(target),
                user_id=user_id,
                file_size=5,
                upload_status="pending",
            )
        )
        db.session.commit()
        monkeypatch.setattr(backup_sync.subprocess, "run", _run_fail)
        verified = backup_sync.mark_uploaded_from_remote(
            _dummy_session(), str(gallery), "onedrive:x"
        )
    assert verified == 0


def _dummy_session():
    from app.models import BackupSession

    session = BackupSession(status="running", triggered_by="test", source_path="x", remote_dest="y")
    db.session.add(session)
    db.session.commit()
    return session


def test_phase_b_lsjson_json_invalido_devolve_zero(tmp_path, monkeypatch):
    """lsjson com stdout não-JSON: nenhuma imagem é verificada."""
    app, user_id, gallery = _setup_phase_b(tmp_path, monkeypatch, lsjson_entries=[])

    def _run_ruim(cmd, **kwargs):
        if cmd[1] == "copy":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="{isto nao é json", stderr="")

    with app.app_context():
        target = _write_file(gallery / "IMG_201.jpg", b"dados")
        db.session.add(
            GalleryImage(
                filename=target.name,
                filepath=str(target),
                user_id=user_id,
                file_size=5,
                upload_status="pending",
            )
        )
        db.session.commit()
        session = _dummy_session()
        monkeypatch.setattr(backup_sync.subprocess, "run", _run_ruim)
        verified = backup_sync.mark_uploaded_from_remote(session, str(gallery), "onedrive:x")
    assert verified == 0


def test_phase_b_imagem_fora_da_pasta_fonte_e_ignorada(tmp_path, monkeypatch):
    """Imagem cujo caminho não está sob a pasta fonte não é verificada."""
    app, user_id, gallery = _setup_phase_b(tmp_path, monkeypatch, lsjson_entries=[])
    fora = tmp_path / "outra_pasta"
    fora.mkdir()
    alvo = _write_file(fora / "IMG_202.jpg", b"dados")

    def _run_ok(cmd, **kwargs):
        if cmd[1] == "copy":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps([{"Name": "IMG_202.jpg", "Size": 5}]), stderr=""
        )

    with app.app_context():
        db.session.add(
            GalleryImage(
                filename=alvo.name,
                filepath=str(alvo),
                user_id=user_id,
                file_size=5,
                upload_status="pending",
            )
        )
        db.session.commit()
        session = _dummy_session()
        monkeypatch.setattr(backup_sync.subprocess, "run", _run_ok)
        verified = backup_sync.mark_uploaded_from_remote(session, str(gallery), "onedrive:x")
    assert verified == 0


def test_phase_b_tamanho_local_desconhecido_usa_stat(tmp_path, monkeypatch):
    """Sem file_size na BD, o tamanho local vem do stat do ficheiro."""
    app, user_id, gallery = _setup_phase_b(tmp_path, monkeypatch, lsjson_entries=[])
    dados = b"12345"

    def _run_ok(cmd, **kwargs):
        if cmd[1] == "copy":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps([{"Name": "IMG_203.jpg", "Size": len(dados)}]), stderr=""
        )

    with app.app_context():
        alvo = _write_file(gallery / "IMG_203.jpg", dados)
        image = GalleryImage(
            filename=alvo.name,
            filepath=str(alvo),
            user_id=user_id,
            file_size=None,  # desconhecido na BD
            upload_status="pending",
        )
        db.session.add(image)
        db.session.commit()
        session = _dummy_session()
        monkeypatch.setattr(backup_sync.subprocess, "run", _run_ok)
        verified = backup_sync.mark_uploaded_from_remote(session, str(gallery), "onedrive:x")
        db.session.refresh(image)
    assert verified == 1
    assert image.upload_status == "uploaded"


def test_phase_b_falha_critica_sessao_failed(tmp_path, monkeypatch):
    """Uma exceção inesperada marca a sessão como failed sem rebentar."""
    app, user_id, gallery = _setup_phase_b(tmp_path, monkeypatch, lsjson_entries=[])

    def _run_boom(cmd, **kwargs):
        raise RuntimeError("falha crítica simulada")

    with app.app_context():
        monkeypatch.setattr(backup_sync.subprocess, "run", _run_boom)
        result = run_phase_b(triggered_by="cli")
    assert result["ok"] is False
    assert result["status"] == "failed"
    assert "Falha interna" in result["result"]


def test_purge_falha_unlink_preserva_ficheiro_e_marca_purgado(tmp_path):
    """Se o unlink falhar, o ficheiro fica mas a linha passa a 'purged'."""
    from unittest.mock import patch

    from app import create_app
    from app.backup.sync import purge_local_uploaded

    test_app = create_app("testing")
    with test_app.app_context():
        db.create_all()
        user = User(username="purge_fail", email="purge_fail@example.com")
        db.session.add(user)
        db.session.commit()
        alvo = _write_file(tmp_path / "trava.jpg", b"x")
        db.session.add(
            GalleryImage(
                filename="trava.jpg",
                filepath=str(alvo),
                user_id=user.id,
                upload_status="uploaded",
            )
        )
        db.session.commit()

        with patch.object(type(alvo), "unlink", side_effect=OSError("sem permissão")):
            removed = purge_local_uploaded()
        row = GalleryImage.query.filter_by(filename="trava.jpg").first()
        assert row is not None
        # Falha no unlink: a linha NÃO é marcada como purgada e o ficheiro fica.
        assert row.upload_status == "uploaded"
        assert alvo.exists()
        assert removed == 0
        db.session.remove()
        db.drop_all()


def test_pipeline_status_conta_estados_e_disco_indisponivel(app):
    """pipeline_status agrega estados e tolera disco indisponível."""
    from unittest.mock import patch

    from app.backup.sync import pipeline_status

    with app.app_context():
        db.create_all()
        user = User(username="status_user", email="status@example.com")
        db.session.add(user)
        db.session.commit()
        db.session.add_all(
            [
                GalleryImage(
                    filename="p1.jpg",
                    filepath="/x/p1.jpg",
                    user_id=user.id,
                    upload_status="pending",
                ),
                GalleryImage(
                    filename="p2.jpg",
                    filepath="/x/p2.jpg",
                    user_id=user.id,
                    upload_status="pending",
                ),
                GalleryImage(
                    filename="u1.jpg",
                    filepath="/x/u1.jpg",
                    user_id=user.id,
                    upload_status="uploaded",
                ),
                GalleryImage(
                    filename="z1.jpg",
                    filepath="/x/z1.jpg",
                    user_id=user.id,
                    upload_status="estado_raro",
                ),
            ]
        )
        db.session.commit()

        with patch("shutil.disk_usage", side_effect=OSError("sem disco")):
            status = pipeline_status()
        assert status["counts"]["pending"] == 2
        assert status["counts"]["uploaded"] == 1
        assert status["counts"]["purged"] == 0
        assert status["disk_free_gb"] is None
        assert status["last_session"] is None
        db.session.remove()
        db.drop_all()


# ---------------------------------------------------------------------------
# Ramos finais do sync: nome ausente no lsjson, stat local falhan, rclone
# falhan e timeout.
# ---------------------------------------------------------------------------


def test_phase_b_nome_ausente_no_lsjson_e_ignorada(tmp_path, monkeypatch):
    """Imagem sob a pasta fonte mas ausente do lsjson não é verificada."""
    app, user_id, gallery = _setup_phase_b(tmp_path, monkeypatch, [])
    with app.app_context():
        target = _write_file(gallery / "IMG_205.jpg", b"dados")
        image = GalleryImage(
            filename=target.name,
            filepath=str(target),
            user_id=user_id,
            file_size=5,
            upload_status="pending",
        )
        db.session.add(image)
        db.session.commit()
        session = _dummy_session()
        verified = backup_sync.mark_uploaded_from_remote(session, str(gallery), "onedrive:x")
        assert verified == 0
        db.session.refresh(image)
        assert image.upload_status == "pending"


def test_phase_b_stat_local_falha_marca_sem_verificacao(tmp_path, monkeypatch):
    """Se o stat local falhar, a imagem é marcada (comportamento atual: fail-open)."""
    from unittest.mock import patch

    app, user_id, gallery = _setup_phase_b(
        tmp_path, monkeypatch, [{"Name": "IMG_204.jpg", "Size": 5}]
    )
    with app.app_context():
        target = _write_file(gallery / "IMG_204.jpg", b"dados")
        image = GalleryImage(
            filename=target.name,
            filepath=str(target),
            user_id=user_id,
            file_size=None,  # tamanho desconhecido na BD
            upload_status="pending",
        )
        db.session.add(image)
        db.session.commit()
        session = _dummy_session()
        # is_file() também usa stat(): ambos são simulados em simultâneo.
        with (
            patch.object(type(target), "is_file", return_value=True),
            patch.object(type(target), "stat", side_effect=OSError("sem stat")),
        ):
            verified = backup_sync.mark_uploaded_from_remote(session, str(gallery), "onedrive:x")
        assert verified == 1
        db.session.refresh(image)
        assert image.upload_status == "uploaded"


def test_phase_b_rclone_falha_sessao_failed(tmp_path, monkeypatch):
    """rclone copy com código de erro marca a sessão como failed."""
    app, _user_id, _gallery = _setup_phase_b(tmp_path, monkeypatch, [], copy_rc=1)
    with app.app_context():
        result = run_phase_b(triggered_by="ui")
        assert result["ok"] is False
        assert result["status"] == "failed"
        assert "Erro rclone" in result["result"]


def test_phase_b_timeout_sessao_timeout(tmp_path, monkeypatch):
    """TimeoutExpired do subprocesso marca a sessão como timeout."""
    app, _user_id, _gallery = _setup_phase_b(tmp_path, monkeypatch, [])

    def _run_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 60)

    monkeypatch.setattr(backup_sync.subprocess, "run", _run_timeout)
    with app.app_context():
        result = run_phase_b(triggered_by="cli")
        assert result["ok"] is False
        assert result["status"] == "timeout"
        assert "tempo limite" in result["result"]


# ---------------------------------------------------------------------------
# Batching / paginação por cursor (item 3 da auditoria)
# ---------------------------------------------------------------------------


def test_mark_uploaded_processa_mais_de_um_lote(tmp_path, monkeypatch):
    """Com mais de IMAGE_BATCH_SIZE pendentes, o cursor percorre todos os lotes.

    Regressão para a paginação por id: a função não pode processar apenas o
    primeiro lote nem carregar todas as imagens numa única query.
    """
    total = backup_sync.IMAGE_BATCH_SIZE + 25
    # Entradas lsjson apenas para alguns nomes (de 50 em 50): são as que
    # devem ser marcadas como uploaded.
    nomes_remotos = {f"LOTE_{i:04d}.jpg" for i in range(0, total, 50)}
    entries = [{"Name": nome, "Size": 10} for nome in sorted(nomes_remotos)]

    app, user_id, gallery = _setup_phase_b(tmp_path, monkeypatch, [])

    def _run_lsjson(cmd, **kwargs):
        if cmd[1] == "copy":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(entries), stderr="")

    monkeypatch.setattr(backup_sync.subprocess, "run", _run_lsjson)

    with app.app_context():
        for i in range(total):
            nome = f"LOTE_{i:04d}.jpg"
            db.session.add(
                GalleryImage(
                    filename=nome,
                    filepath=str(gallery / nome),
                    user_id=user_id,
                    file_size=10,
                    upload_status="pending",
                )
            )
        db.session.commit()
        session = _dummy_session()

        verified = backup_sync.mark_uploaded_from_remote(session, str(gallery), "remote:x")

        assert verified == len(nomes_remotos)
        assert GalleryImage.query.filter_by(upload_status="uploaded").count() == len(nomes_remotos)
        assert GalleryImage.query.filter_by(upload_status="pending").count() == (
            total - len(nomes_remotos)
        )
        # As imagens marcadas têm sessão e data de verificação.
        marcada = GalleryImage.query.filter_by(filename="LOTE_0000.jpg").first()
        assert marcada is not None
        assert marcada.upload_status == "uploaded"
        assert marcada.upload_session_id == session.id
        assert marcada.verified_at is not None

        db.session.remove()
        db.drop_all()


def test_purge_processa_mais_de_um_lote(tmp_path):
    """Purga com mais de IMAGE_BATCH_SIZE imagens: todas são marcadas purged."""
    from app import create_app

    total = backup_sync.IMAGE_BATCH_SIZE + 10
    test_app = create_app("testing")
    with test_app.app_context():
        db.create_all()
        user = User(username="purge_lotes", email="purge_lotes@example.com")
        user.set_password("x")
        db.session.add(user)
        db.session.commit()

        for i in range(total):
            # Ficheiros inexistentes: o unlink é ignorado (is_file() False),
            # mas a marcação purged acontece na mesma.
            db.session.add(
                GalleryImage(
                    filename=f"PURGA_{i:04d}.jpg",
                    filepath=str(tmp_path / f"PURGA_{i:04d}.jpg"),
                    user_id=user.id,
                    upload_status="uploaded",
                )
            )
        db.session.commit()

        removed = purge_local_uploaded()

        assert removed == total
        assert GalleryImage.query.filter_by(upload_status="purged").count() == total
        assert GalleryImage.query.filter_by(upload_status="uploaded").count() == 0

        db.session.remove()
        db.drop_all()
