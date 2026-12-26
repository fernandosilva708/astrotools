# SPDX-License-Identifier: GPL-2.0-only
"""Testes da cópia de segurança da base de dados (snapshot + rclone verificado).

O pipeline da Fase B só protege as imagens da galeria; o diário de
observações, os utilizadores e as configurações vivem na base SQLite. Estes
testes cobrem o snapshot coerente (API ``backup`` do ``sqlite3``), o cálculo
do destino ``backups`` irmão do remoto da galeria, o envio verificado via
lsjson (com rclone simulado), o lock próprio e as rotas de administração.
"""

import json
import sqlite3
from pathlib import Path

import pytest

from app import create_app, db
from app.backup import database as database_mod
from app.backup import routes as backup_routes
from app.backup.database import (
    DATABASE_BACKUP_JOB_KEY,
    database_backup_dest,
    database_file_path,
    run_database_backup,
    snapshot_database,
)
from app.jobs import BackgroundJobService
from app.models import BackupSession, User


@pytest.fixture
def file_app(tmp_path, monkeypatch):
    """App com base de dados em ficheiro (o snapshot exige SQLite em disco).

    Segue o padrão de ``tests/test_thread_safety.py``: o URI é alterado em
    ``TestingConfig`` ANTES do ``create_app`` (o engine é ligado na criação
    da aplicação e ``create_app`` já acede a ``db.engine`` para inspecionar
    o esquema). O ``dispose`` acontece dentro do contexto (Flask-SQLAlchemy
    3.x só permite ``db.engine`` com aplicação activa).
    """
    import config

    db_file = tmp_path / "backup_database.db"
    monkeypatch.setattr(config.TestingConfig, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_file}")

    app = create_app("testing")
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


def _create_user(username: str, *, is_admin: bool = False, password: str = "password123") -> User:
    user = User(username=username, email=f"{username}@example.com", is_admin=is_admin)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, username: str, password: str = "password123"):
    return client.post("/auth/login", data={"username": username, "password": password})


def _fake_rclone(monkeypatch, *, copy_returncode: int = 0, lsjson_missing: bool = False):
    """Substitui ``subprocess.run`` por um rclone simulado (copy + lsjson).

    O ``lsjson`` devolve o snapshot copiado (nome e tamanho reais) para a
    verificação passar; com ``lsjson_missing`` o remoto "esquece" o ficheiro
    e a verificação falha (estado parcial).
    """
    captured: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        if cmd[1] == "copy":
            source = Path(str(cmd[2]))
            captured["name"] = source.name
            captured["size"] = source.stat().st_size
            captured["dest"] = str(cmd[3])

            class Result:
                returncode = copy_returncode
                stdout = ""
                stderr = "erro simulado do rclone" if copy_returncode else ""

            return Result()
        if cmd[1] == "lsjson":
            entries = []
            if not lsjson_missing and "name" in captured:
                entries = [{"Name": captured["name"], "Size": captured["size"]}]
            payload = json.dumps(entries)

            class Result:  # noqa: F811
                returncode = 0
                stdout = payload
                stderr = ""

            return Result()
        raise AssertionError(f"comando inesperado: {cmd}")

    monkeypatch.setattr(database_mod.subprocess, "run", fake_run)
    return captured


# --- Funções puras ---------------------------------------------------------


@pytest.mark.parametrize(
    ("remote", "expected"),
    [
        ("proton:AstroTools/gallery", "proton:AstroTools/backups"),
        ("proton:gallery", "proton:backups"),
        ("proton:", "proton:backups"),
        ("cifs:disco/a/b", "cifs:disco/a/backups"),
        ("sem-dois-pontos", "sem-dois-pontos"),
    ],
)
def test_database_backup_dest(remote: str, expected: str):
    assert database_backup_dest(remote) == expected


def test_database_file_path_rejects_memoria(app):
    """A base em memória (testes) não pode ser copiada: ValueError clara."""
    with app.app_context():
        with pytest.raises(ValueError):
            database_file_path()


def test_database_file_path_ficheiro(file_app, tmp_path):
    with file_app.app_context():
        assert database_file_path() == tmp_path / "backup_database.db"


# --- Snapshot -------------------------------------------------------------


def test_snapshot_database_coerente(file_app, tmp_path):
    """O snapshot é um SQLite válido com os dados actuais da base."""
    _create_user("snap_user")
    with file_app.app_context():
        dest = snapshot_database(tmp_path / "snapshots")
        assert dest.is_file()
        assert dest.name.startswith("astrotools-")
        conn = sqlite3.connect(str(dest))
        try:
            count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            assert count == 1
        finally:
            conn.close()


def test_snapshot_database_falta_ficheiro(file_app, tmp_path, monkeypatch):
    """Se o ficheiro da base desaparecer, o snapshot falha com FileNotFoundError."""
    with file_app.app_context():
        monkeypatch.setattr(database_mod, "database_file_path", lambda: tmp_path / "nao_existe.db")
        with pytest.raises(FileNotFoundError):
            snapshot_database(tmp_path / "snapshots")


# --- run_database_backup --------------------------------------------------


def test_run_database_backup_sem_remote(file_app):
    """Sem RCLONE_REMOTE configurado falha sem criar sessão nem lock."""
    with file_app.app_context():
        result = run_database_backup()
        assert result["ok"] is False
        assert result["status"] == "failed"
        assert result["session_id"] is None
        assert db.session.query(BackupSession).count() == 0


def test_run_database_backup_sucesso(file_app, tmp_path, monkeypatch):
    """Caminho feliz: cópia verificada, sessão concluída e snapshot removido."""
    _create_user("db_user")
    captured = _fake_rclone(monkeypatch)
    monkeypatch.setattr(
        database_mod, "get_runtime_config", lambda key, default="": "proton:AstroTools/gallery"
    )

    with file_app.app_context():
        result = run_database_backup(triggered_by="cli", user_id=1)
        assert result["ok"] is True
        assert result["status"] == "completed"

        session = db.session.get(BackupSession, result["session_id"])
        assert session is not None
        assert session.status == "completed"
        assert session.total_files == 1
        assert session.copied_files == 1
        assert session.verified_files == 1
        assert session.remote_dest == "proton:AstroTools/backups"
        assert session.triggered_by == "cli"
        assert session.total_bytes > 0
        # O snapshot local é removido após a execução (artefacto de transferência).
        assert not Path(str(session.source_path)).exists()
        # O destino enviado é a pasta backups irmã do remoto da galeria.
        assert captured["dest"] == "proton:AstroTools/backups"
        # O lock próprio fica liberado.
        status = BackgroundJobService.get_status(DATABASE_BACKUP_JOB_KEY, default_result="")
        assert status["running"] is False


def test_run_database_backup_falha_rclone(file_app, monkeypatch):
    """rclone com código de erro: sessão falhada com amostra do stderr."""
    _create_user("db_fail")
    _fake_rclone(monkeypatch, copy_returncode=23)
    monkeypatch.setattr(
        database_mod, "get_runtime_config", lambda key, default="": "proton:AstroTools/gallery"
    )

    with file_app.app_context():
        result = run_database_backup()
        assert result["ok"] is False
        assert result["status"] == "failed"
        session = db.session.get(BackupSession, result["session_id"])
        assert session is not None
        assert session.status == "failed"
        assert "erro simulado" in (session.error_sample or "")
        assert session.rclone_exit_code == 23


def test_run_database_backup_verificacao_falha(file_app, monkeypatch):
    """Cópia sem erro mas snapshot ausente no remoto: estado parcial."""
    _create_user("db_partial")
    _fake_rclone(monkeypatch, lsjson_missing=True)
    monkeypatch.setattr(
        database_mod, "get_runtime_config", lambda key, default="": "proton:AstroTools/gallery"
    )

    with file_app.app_context():
        result = run_database_backup()
        assert result["ok"] is False
        assert result["status"] == "partial"
        session = db.session.get(BackupSession, result["session_id"])
        assert session is not None
        assert session.status == "partial"
        assert session.verified_files == 0


def test_run_database_backup_lock_ocupado(file_app, monkeypatch):
    """Com o lock próprio tomado, a execução é recusada sem efeitos."""
    _create_user("db_lock")
    _fake_rclone(monkeypatch)
    monkeypatch.setattr(
        database_mod, "get_runtime_config", lambda key, default="": "proton:AstroTools/gallery"
    )

    with file_app.app_context():
        acquired = BackgroundJobService.acquire(
            job_type="backup",
            resource_key=DATABASE_BACKUP_JOB_KEY,
            initial_result="Em curso...",
        )
        assert acquired is not None
        try:
            result = run_database_backup()
            assert result["ok"] is False
            assert result["status"] == "running"
            assert db.session.query(BackupSession).count() == 0
        finally:
            BackgroundJobService.finish(DATABASE_BACKUP_JOB_KEY, status="completed")


# --- Rotas -----------------------------------------------------------------


def test_rota_database_anonimo_redireciona(client):
    assert client.post("/backup/database").status_code == 302


def test_rota_database_nao_admin_proibido(file_app):
    client = file_app.test_client()
    _create_user("db_plain")
    _login(client, "db_plain")
    resp = client.post("/backup/database")
    assert resp.status_code == 403


def test_rota_database_admin_sem_remote(file_app, monkeypatch):
    client = file_app.test_client()
    _create_user("db_admin", is_admin=True)
    _login(client, "db_admin")
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "")

    resp = client.post("/backup/database")
    assert resp.status_code == 302
    with client.session_transaction() as sess:
        flashes = sess.get("_flashes", [])
    assert any(payload["key"] == "backup_db_not_configured" for _cat, payload in flashes)


def test_rota_database_admin_com_remote(file_app, monkeypatch):
    client = file_app.test_client()
    _create_user("db_admin2", is_admin=True)
    _login(client, "db_admin2")
    monkeypatch.setattr(
        backup_routes, "get_runtime_config", lambda key, default="": "proton:AstroTools/gallery"
    )
    started: list[tuple] = []
    monkeypatch.setattr(
        backup_routes,
        "run_database_backup_task",
        lambda app_context, triggered_by="ui", user_id=None: started.append(
            (triggered_by, user_id)
        ),
    )

    resp = client.post("/backup/database")
    assert resp.status_code == 302
    assert started and started[0][0] == "ui"
    with client.session_transaction() as sess:
        flashes = sess.get("_flashes", [])
    assert any(payload["key"] == "backup_db_started" for _cat, payload in flashes)


def test_rota_database_status_json_inclui_cartao(file_app, monkeypatch):
    """status.json passa a incluir o estado da cópia da base (cartão no UI)."""
    client = file_app.test_client()
    _create_user("db_admin3", is_admin=True)
    _login(client, "db_admin3")
    resp = client.get("/backup/status.json")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert "database" in payload
    assert payload["database"]["running"] is False


def test_pagina_backup_mostra_cartao_base_de_dados(file_app):
    client = file_app.test_client()
    _create_user("db_view")
    _login(client, "db_view")
    resp = client.get("/backup/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "backup-db-card" in html
    assert "backup_db_title" in html
    assert "Copiar Base de Dados" in html
