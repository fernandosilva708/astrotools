# SPDX-License-Identifier: GPL-2.0-only
"""Testes do restauro automatizado da base de dados (CLI restore-db)."""

import importlib.util
import json
import shutil
import sqlite3
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from app import create_app, db
from app.backup.database import download_snapshot, verify_sqlite_integrity
from app.models import SystemSetting

ROOT = Path(__file__).resolve().parent.parent
CLI_PATH = ROOT / "scripts" / "backup-sync.py"


@pytest.fixture
def file_app(tmp_path, monkeypatch):
    import config

    db_file = tmp_path / "astrotools.db"
    monkeypatch.setattr(config.TestingConfig, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_file}")
    app = create_app("testing")
    with app.app_context():
        db.create_all()
        db.session.add(SystemSetting(key="RCLONE_REMOTE", value="proton:AstroTools/gallery"))
        db.session.commit()
        yield app, db_file
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


def _make_snapshot(path: Path, name: str = "astrotools-20261231-120000.db") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    dest = path / name
    with sqlite3.connect(dest) as conn:
        conn.execute("CREATE TABLE marker (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO marker (value) VALUES ('restaurado')")
        conn.commit()
    return dest


def test_verify_sqlite_integrity(file_app, tmp_path):
    app, _db_file = file_app
    with app.app_context():
        good = _make_snapshot(tmp_path / "good")
        assert verify_sqlite_integrity(good) is True
        bad = tmp_path / "bad.db"
        bad.write_bytes(b"isto nao e sqlite")
        assert verify_sqlite_integrity(bad) is False


def test_download_snapshot_rejeita_nome_invalido(file_app, tmp_path):
    app, _db_file = file_app
    with app.app_context():
        with pytest.raises(ValueError, match="inválido"):
            download_snapshot("../../etc/passwd", tmp_path)


def test_download_snapshot_verifica_tamanho_e_integridade(file_app, tmp_path):
    app, _db_file = file_app
    remote_dir = tmp_path / "remote"
    remote_dir.mkdir()
    snap = _make_snapshot(remote_dir)
    size = snap.stat().st_size
    local_dir = tmp_path / "local"

    def fake_run(cmd, **kwargs):
        if cmd[1] == "lsjson":
            out = json.dumps([{"Name": snap.name, "Size": size, "IsDir": False}])
        elif cmd[1] == "copy":
            shutil.copy2(snap, local_dir / snap.name)
            out = ""
        else:
            raise AssertionError(f"comando inesperado: {cmd}")
        return subprocess.CompletedProcess(cmd, 0, out, "")

    with app.app_context(), patch("app.backup.database.subprocess.run", side_effect=fake_run):
        dest = download_snapshot(snap.name, local_dir)
    assert dest == local_dir / snap.name
    assert verify_sqlite_integrity(dest)


def test_cli_restore_db_sem_yes_recusa(file_app, capsys):
    app, _db_file = file_app
    spec = importlib.util.spec_from_file_location("backup_sync_cli", CLI_PATH)
    assert spec and spec.loader
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    with app.app_context():
        assert cli._restore_database(None, False) == 1
    assert "--yes" in capsys.readouterr().out


def test_cli_restore_db_substitui_base_e_cria_copia_seguranca(file_app, tmp_path, capsys):
    app, db_file = file_app
    remote_dir = tmp_path / "remote"
    remote_dir.mkdir()
    snap = _make_snapshot(remote_dir)
    lsjson_out = json.dumps([{"Name": snap.name, "Size": snap.stat().st_size, "IsDir": False}])

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["sudo", "-n"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[1] == "lsjson":
            if "AstroTools/backups" in cmd[2]:
                return subprocess.CompletedProcess(
                    cmd, 0, json.dumps([{"Name": snap.name, "Size": snap.stat().st_size}]), ""
                )
            return subprocess.CompletedProcess(cmd, 0, lsjson_out, "")
        if cmd[1] == "copy":
            shutil.copy2(snap, Path(cmd[3]) / snap.name)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"comando inesperado: {cmd}")

    spec = importlib.util.spec_from_file_location("backup_sync_cli", CLI_PATH)
    assert spec and spec.loader
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    with (
        app.app_context(),
        patch.object(cli.subprocess, "run", side_effect=fake_run),
        patch("app.backup.database.subprocess.run", side_effect=fake_run),
    ):
        assert cli._restore_database(snap.name, True) == 0

    with sqlite3.connect(db_file) as conn:
        assert conn.execute("SELECT value FROM marker").fetchone() == ("restaurado",)
    assert any("pre-restore" in p.name for p in db_file.parent.iterdir())
    assert "restaurado em" in capsys.readouterr().out
