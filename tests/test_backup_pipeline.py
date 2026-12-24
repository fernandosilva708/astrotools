# SPDX-License-Identifier: GPL-2.0-only
"""Testes do pipeline de cópia em duas fases (Seestar -> Pi -> OneDrive).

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


def test_fsync_dir_ignored_on_windows(monkeypatch, tmp_path):
    # Em Windows os directórios não podem ser abertos com os.open (o sistema
    # devolve permissões negadas); a função deve ignorar a operação em vez de
    # propagar o erro, para a importação não falhar nesse sistema.
    monkeypatch.setattr(os, "name", "nt")
    _fsync_dir(tmp_path)  # não deve lançar exceção


def test_fsync_dir_tolerates_unopenable_dir(monkeypatch, tmp_path):
    # Sistemas de ficheiros que não suportam fsync de directório não devem
    # falhar a importação; o erro é tolerado.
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
