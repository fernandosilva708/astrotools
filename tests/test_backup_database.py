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


# --- Retenção de snapshots no remoto --------------------------------------


def _fake_rclone_remote(monkeypatch, initial_files: dict[str, int] | None = None):
    """rclone simulado com uma "lista remota" (lsjson/deletefile/copy).

    ``initial_files`` pré-carrega a pasta remota ``backups`` (nome → tamanho).
    Devolve ``(captured, files)``: ``captured["deleted"]`` regista os nomes
    removidos e ``files`` é o estado remoto actualizado (o ``copy`` acrescenta
    o snapshot novo à lista).
    """
    files: dict[str, int] = dict(initial_files or {})
    captured: dict[str, list] = {"deleted": [], "copies": []}

    def fake_run(cmd, **kwargs):
        if cmd[1] == "copy":
            source = Path(str(cmd[2]))
            files[source.name] = source.stat().st_size
            captured["copies"].append((source.name, str(cmd[3])))

            class Result:
                returncode = 0
                stdout = ""
                stderr = ""

            return Result()
        if cmd[1] == "lsjson":
            entries = [{"Name": name, "Size": size} for name, size in files.items()]

            class Result:  # noqa: F811
                returncode = 0
                stdout = json.dumps(entries)
                stderr = ""

            return Result()
        if cmd[1] == "deletefile":
            # cmd[2] é "<dest>/<nome>"; o nome é o último segmento do caminho.
            name = str(cmd[2]).rsplit("/", 1)[-1]
            if name in files:
                del files[name]
                captured["deleted"].append(name)

            class Result:  # noqa: F811
                returncode = 0
                stdout = ""
                stderr = ""

            return Result()
        raise AssertionError(f"comando inesperado: {cmd}")

    monkeypatch.setattr(database_mod.subprocess, "run", fake_run)
    return captured, files


def _set_keep_setting(monkeypatch, keep: str, remote: str = "proton:AstroTools/gallery"):
    """Substitui ``get_runtime_config`` por um mapa de configurações de teste."""
    settings = {"RCLONE_REMOTE": remote, "DB_BACKUP_KEEP": keep}
    monkeypatch.setattr(
        database_mod, "get_runtime_config", lambda key, default=None: settings.get(key, default)
    )


def test_prune_mantem_apenas_os_snapshots_recentes(file_app, monkeypatch):
    """Com 5 snapshots no remoto e retenção 2, os 3 mais antigos são removidos."""
    captured, files = _fake_rclone_remote(
        monkeypatch,
        initial_files={
            "astrotools-20260101-120000.db": 100,
            "astrotools-20260102-120000.db": 101,
            "astrotools-20260103-120000.db": 102,
            "astrotools-20260104-120000.db": 103,
            "astrotools-20260105-120000.db": 104,
        },
    )
    _set_keep_setting(monkeypatch, "2")

    with file_app.app_context():
        kept, removed = database_mod.prune_old_snapshots("proton:AstroTools/gallery")

    assert removed == 3
    assert kept == 2
    assert sorted(captured["deleted"]) == [
        "astrotools-20260101-120000.db",
        "astrotools-20260102-120000.db",
        "astrotools-20260103-120000.db",
    ]
    assert sorted(files) == [
        "astrotools-20260104-120000.db",
        "astrotools-20260105-120000.db",
    ]


def test_prune_ignora_ficheiros_que_nao_sao_snapshots(file_app, monkeypatch):
    """Outros ficheiros da pasta backups (e directorias) nunca são tocados."""
    captured, files = _fake_rclone_remote(
        monkeypatch,
        initial_files={
            "astrotools-20260101-120000.db": 100,
            "astrotools-20260102-120000.db": 101,
            "astrotools-20260103-120000.db": 102,
            "notas.txt": 50,
            "astrotools-20260104-120000.db.tmp": 60,
            "astrotools-invalido.db": 70,
        },
    )
    _set_keep_setting(monkeypatch, "1")

    with file_app.app_context():
        database_mod.prune_old_snapshots("proton:AstroTools/gallery")

    # Só os snapshots antigos seguem o padrão são removidos; o mais recente
    # fica e os ficheiros fora do padrão são intocados.
    assert captured["deleted"] == [
        "astrotools-20260101-120000.db",
        "astrotools-20260102-120000.db",
    ]
    assert "notas.txt" in files
    assert "astrotools-20260104-120000.db.tmp" in files
    assert "astrotools-invalido.db" in files
    assert "astrotools-20260103-120000.db" in files


def test_prune_desligada_com_zero(file_app, monkeypatch):
    """DB_BACKUP_KEEP=0 desliga a poda: nada é listado nem removido."""
    captured, files = _fake_rclone_remote(
        monkeypatch,
        initial_files={"astrotools-20260101-120000.db": 100},
    )
    _set_keep_setting(monkeypatch, "0")

    with file_app.app_context():
        kept, removed = database_mod.prune_old_snapshots("proton:AstroTools/gallery")

    assert (kept, removed) == (0, 0)
    assert captured["deleted"] == []
    assert captured["copies"] == []
    assert files == {"astrotools-20260101-120000.db": 100}


def test_prune_valor_invalido_recorre_a_predefinicao(file_app, monkeypatch):
    """Um valor não numérico usa a predefinição (30): com poucos ficheiros nada sai."""
    captured, _files = _fake_rclone_remote(
        monkeypatch,
        initial_files={
            "astrotools-20260101-120000.db": 100,
            "astrotools-20260102-120000.db": 101,
        },
    )
    _set_keep_setting(monkeypatch, "abc")

    with file_app.app_context():
        kept, removed = database_mod.prune_old_snapshots("proton:AstroTools/gallery")

    assert (kept, removed) == (2, 0)
    assert captured["deleted"] == []


def test_prune_lsjson_com_falha_nao_remove_nada(file_app, monkeypatch):
    """Se o lsjson da poda falhar, a poda aborta em segurança sem apagar nada."""

    def fake_run(cmd, **kwargs):
        if cmd[1] == "lsjson":

            class Result:
                returncode = 8
                stdout = ""
                stderr = "erro de rede simulado"

            return Result()
        raise AssertionError(f"comando inesperado: {cmd}")

    monkeypatch.setattr(database_mod.subprocess, "run", fake_run)
    _set_keep_setting(monkeypatch, "1")

    with file_app.app_context():
        kept, removed = database_mod.prune_old_snapshots("proton:AstroTools/gallery")

    assert (kept, removed) == (0, 0)


def test_run_database_backup_poda_apos_sucesso(file_app, monkeypatch):
    """Após a cópia verificada, a retenção poda os antigos e o resumo reporta."""
    captured, files = _fake_rclone_remote(
        monkeypatch,
        initial_files={
            "astrotools-20260101-120000.db": 100,
            "astrotools-20260102-120000.db": 101,
            "astrotools-20260103-120000.db": 102,
        },
    )
    _set_keep_setting(monkeypatch, "2")

    with file_app.app_context():
        result = run_database_backup()
        assert result["ok"] is True
        assert "Retenção" in result["result"]
        assert "2 mantido(s)" in result["result"]

    # O snapshot novo fica no remoto junto com o mais antigo dos 3 iniciais
    # (retenção 2); os dois primeiros são removidos.
    new_name = captured["copies"][0][0]
    assert captured["deleted"] == [
        "astrotools-20260101-120000.db",
        "astrotools-20260102-120000.db",
    ]
    assert sorted(files) == sorted(["astrotools-20260103-120000.db", new_name])


def test_run_database_backup_sem_poda_quando_retencao_desligada(file_app, monkeypatch):
    """Com DB_BACKUP_KEEP=0 a cópia conclui sem tocar nos snapshots existentes."""
    captured, files = _fake_rclone_remote(
        monkeypatch,
        initial_files={"astrotools-20260101-120000.db": 100},
    )
    _set_keep_setting(monkeypatch, "0")

    with file_app.app_context():
        result = run_database_backup()
        assert result["ok"] is True
        assert "Retenção" not in result["result"]

    assert captured["deleted"] == []
    assert len(files) == 2  # o antigo + o snapshot novo


# --- Listagem dos snapshots remotos (cartão /backup) -----------------------


def _fake_lsjson(monkeypatch, entries: list[dict], *, returncode: int = 0):
    """rclone simulado que só responde ao lsjson com ``entries``."""

    def fake_run(cmd, **kwargs):
        assert cmd[1] == "lsjson", f"comando inesperado: {cmd}"

        class Result:
            def __init__(self):
                self.returncode = returncode
                self.stdout = json.dumps(entries) if returncode == 0 else ""
                self.stderr = ""

        return Result()

    monkeypatch.setattr(database_mod.subprocess, "run", fake_run)


def test_list_remote_snapshots_ordena_filtra_e_inclui_detalhes(monkeypatch):
    """Só os ficheiros com padrão de snapshot entram, do mais recente ao mais antigo."""
    _fake_lsjson(
        monkeypatch,
        [
            {
                "Name": "astrotools-20260101-120000.db",
                "Size": 100,
                "ModTime": "2026-01-01T12:00:00.000000000Z",
            },
            {
                "Name": "astrotools-20260103-120000.db",
                "Size": 102,
                "ModTime": "2026-01-03T12:00:00Z",
            },
            {
                "Name": "astrotools-20260102-120000.db",
                "Size": 101,
                "ModTime": "2026-01-02T12:00:00Z",
            },
            {"Name": "notas.txt", "Size": 50, "ModTime": "2026-01-04T12:00:00Z"},
        ],
    )

    snapshots = database_mod.list_remote_snapshots("proton:AstroTools/gallery")

    assert [item["name"] for item in snapshots] == [
        "astrotools-20260103-120000.db",
        "astrotools-20260102-120000.db",
        "astrotools-20260101-120000.db",
    ]
    assert snapshots[0]["size"] == 102
    assert snapshots[0]["modified"] == "2026-01-03 12:00:00"


def test_list_remote_snapshots_sem_entradas(monkeypatch):
    """Pasta vazia devolve lista vazia (sem exceção)."""
    _fake_lsjson(monkeypatch, [])
    assert database_mod.list_remote_snapshots("proton:AstroTools/gallery") == []


def test_list_remote_snapshots_lsjson_falha_levanta_erro(monkeypatch):
    """lsjson com código de saída != 0 levanta SnapshotListError."""
    _fake_lsjson(monkeypatch, [], returncode=8)
    with pytest.raises(database_mod.SnapshotListError):
        database_mod.list_remote_snapshots("proton:AstroTools/gallery")


def test_rota_snapshots_anonimo_redireciona(client):
    assert client.get("/backup/database/snapshots.json").status_code == 302


def test_rota_snapshots_nao_admin_proibido(file_app):
    client = file_app.test_client()
    _create_user("snap_plain")
    _login(client, "snap_plain")
    resp = client.get("/backup/database/snapshots.json")
    assert resp.status_code == 403


def test_rota_snapshots_admin_sem_remote(file_app, monkeypatch):
    client = file_app.test_client()
    _create_user("snap_admin", is_admin=True)
    _login(client, "snap_admin")
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "")

    resp = client.get("/backup/database/snapshots.json")
    assert resp.status_code == 400
    payload = resp.get_json()
    assert payload["error_key"] == "backup_db_not_configured"


def test_rota_snapshots_admin_lista_e_reporta_retencao(file_app, monkeypatch):
    client = file_app.test_client()
    _create_user("snap_admin2", is_admin=True)
    _login(client, "snap_admin2")
    monkeypatch.setattr(
        backup_routes, "get_runtime_config", lambda key, default="": "proton:AstroTools/gallery"
    )
    _set_keep_setting(monkeypatch, "5")
    _fake_lsjson(
        monkeypatch,
        [
            {
                "Name": "astrotools-20260101-120000.db",
                "Size": 100,
                "ModTime": "2026-01-01T12:00:00Z",
            },
            {
                "Name": "astrotools-20260102-120000.db",
                "Size": 101,
                "ModTime": "2026-01-02T12:00:00Z",
            },
        ],
    )

    resp = client.get("/backup/database/snapshots.json")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["keep"] == 5
    assert [item["name"] for item in payload["snapshots"]] == [
        "astrotools-20260102-120000.db",
        "astrotools-20260101-120000.db",
    ]


def test_rota_snapshots_admin_lsjson_falha_devolve_erro_traduzivel(file_app, monkeypatch):
    client = file_app.test_client()
    _create_user("snap_admin3", is_admin=True)
    _login(client, "snap_admin3")
    monkeypatch.setattr(
        backup_routes, "get_runtime_config", lambda key, default="": "proton:AstroTools/gallery"
    )
    _fake_lsjson(monkeypatch, [], returncode=8)

    resp = client.get("/backup/database/snapshots.json")
    assert resp.status_code == 502
    assert resp.get_json()["error_key"] == "backup_db_snapshots_error"


def test_pagina_backup_botao_snapshots_so_para_admin(file_app):
    """O botão de listagem só aparece no cartão para administradores."""
    admin = file_app.test_client()
    _create_user("snap_view_admin", is_admin=True)
    _login(admin, "snap_view_admin")
    html = admin.get("/backup/").get_data(as_text=True)
    assert "backup-db-snapshots-btn" in html
    assert "backup_db_snapshots_btn" in html

    # O Flask-Login guarda o utilizador autenticado em ``g._login_user`` e o
    # ``g`` vive no contexto de aplicação — que a fixture mantém aberto entre
    # pedidos. Sem limpar o estado em fuga, o cliente seguinte herdaria o
    # administrador (``current_user.is_authenticated`` ficava True mesmo com a
    # sessão vazia). Em produção cada pedido cria um contexto novo, pelo que
    # o problema só existe nos testes com dois clientes na mesma app.
    from flask import g

    g.pop("_login_user", None)

    plain = file_app.test_client()
    _create_user("snap_view_plain")
    _login(plain, "snap_view_plain")
    html = plain.get("/backup/").get_data(as_text=True)
    assert "backup-db-snapshots-btn" not in html
    # Confirma que o pedido seguinte autenticou mesmo o utilizador simples
    # (e não um redirect para o login, que passaria a asserção acima por engano).
    assert "Terminar Sessão" in html
