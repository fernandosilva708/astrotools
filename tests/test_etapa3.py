# SPDX-License-Identifier: GPL-2.0-only
"""Testes da Etapa 3: jobs persistentes, segurança, cache, paginação, udisks2 e migrações."""

from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from flask_migrate import upgrade
from sqlalchemy import inspect

from app import create_app, db
from app.backup.routes import (
    BACKUP_JOB_KEY,
    _build_unmount_command,
    detect_seestar_usb,
    get_backup_status,
    run_rclone_task,
)
from app.ephemeris.service import _is_file_fresh, get_iss, get_mpc_body
from app.jobs import BackgroundJobService, ExternalCacheService
from app.models import BackgroundJob, GalleryImage, Location, Observation, PlateSolveAttempt, User
from app.security import rate_limiter, validate_password_policy


def _create_user(username: str, *, is_admin: bool = False) -> User:
    user = User(username=username, email=f"{username}@example.com", is_admin=is_admin)
    user.set_password("Segredo123")
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, username: str, password: str = "Segredo123"):
    return client.post(
        "/auth/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )


# ---------------------------------------------------------------------------
# A-03 / A-04: BackgroundJob persistente, lock atómico e recuperação de stale
# ---------------------------------------------------------------------------
def test_background_job_atomic_lock_and_stale_recovery(app):
    job = BackgroundJobService.acquire(
        job_type="backup",
        resource_key=BACKUP_JOB_KEY,
        initial_result="Em curso...",
    )
    assert job is not None
    assert job.running is True

    # Segunda aquisição concorrente enquanto activo deve falhar
    second = BackgroundJobService.acquire(
        job_type="backup",
        resource_key=BACKUP_JOB_KEY,
        initial_result="Duplicado",
    )
    assert second is None

    # Simular lock obsoleto de worker morto
    stale_time = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
    job.heartbeat_at = stale_time
    job.started_at = stale_time
    db.session.commit()

    recovered = BackgroundJobService.acquire(
        job_type="backup",
        resource_key=BACKUP_JOB_KEY,
        initial_result="Recuperado",
        stale_after_seconds=3600,
    )
    assert recovered is not None
    assert recovered.last_result == "Recuperado"
    assert recovered.running is True

    BackgroundJobService.finish(
        BACKUP_JOB_KEY, status="completed", last_result="Concluído", last_count=3
    )
    status = get_backup_status()
    assert status["running"] is False
    assert status["last_result"] == "Concluído"
    assert status["last_count"] == 3


def test_backup_status_survives_across_app_instances(tmp_path, monkeypatch):
    db_file = tmp_path / "shared_jobs.db"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    import config

    monkeypatch.setattr(config.TestingConfig, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_file}")

    app1 = create_app("testing")
    with app1.app_context():
        db.create_all()
        user = _create_user("worker1")
        src = tmp_path / "rclone_src"
        src.mkdir()
        img_file = src / "foto.jpg"
        img_file.write_bytes(b"img")
        img = GalleryImage(
            filename="foto.jpg",
            filepath=str(img_file),
            user_id=user.id,
            file_size=3,
            upload_status="pending",
        )
        db.session.add(img)
        db.session.commit()

        app1.config["RCLONE_REMOTE"] = "onedrive:astro"
        app1.config["RCLONE_PATH"] = str(src)

        lsjson = json.dumps([{"Name": "foto.jpg", "Size": 3, "IsDir": False}])

        def fake_run(cmd, **kwargs):
            if cmd[1] == "copy":
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout=lsjson, stderr="")

        with patch("app.backup.sync.subprocess.run", side_effect=fake_run):
            # run_rclone_task -> run_phase_b adquire o lock por iniciativa própria.
            run_rclone_task(app1.app_context(), "cli", user.id)

    # Segundo "worker" com nova app lê o mesmo estado da BD
    app2 = create_app("testing")
    with app2.app_context():
        status = get_backup_status()
        assert status["running"] is False
        assert "Sucesso" in status["last_result"]
        persisted_job = BackgroundJob.query.filter_by(resource_key=BACKUP_JOB_KEY).one()
        assert persisted_job.status == "completed"


def test_stale_jobs_recovered_on_startup(tmp_path, monkeypatch):
    db_file = tmp_path / "startup_recovery.db"
    monkeypatch.setenv("APP_ENV", "testing")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    import config

    monkeypatch.setattr(config.TestingConfig, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_file}")

    app1 = create_app("testing")
    with app1.app_context():
        db.create_all()
        old = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=3)
        db.session.add(
            BackgroundJob(
                job_type="gallery_ingest",
                resource_key="gallery_ingest",
                status="running",
                running=True,
                started_at=old,
                heartbeat_at=old,
            )
        )
        db.session.commit()

    app2 = create_app("testing")
    with app2.app_context():
        job = BackgroundJob.query.filter_by(resource_key="gallery_ingest").one()
        assert job.running is False
        assert job.status == "stale_recovered"


# ---------------------------------------------------------------------------
# M-04 / M-05 / M-19: política de palavras-passe, rate limiting, validação e IDOR
# ---------------------------------------------------------------------------
def test_password_policy_and_register_enforcement(app, client):
    rate_limiter.reset()
    assert validate_password_policy("abc") != []
    assert validate_password_policy("apenasletras") != []
    assert validate_password_policy("12345678") != []
    assert validate_password_policy("Segredo123") == []

    resp = client.post(
        "/auth/register",
        data={
            "username": "novoastro",
            "email": "novoastro@example.com",
            "password": "fraca",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "pelo menos 8 caracteres" in resp.get_data(as_text=True)
    assert User.query.filter_by(username="novoastro").first() is None


def test_login_rate_limiting_blocks_after_threshold(app, client):
    rate_limiter.reset()
    _create_user("rl_user")
    app.config["AUTH_RATE_LIMIT_LOGIN"] = 3
    app.config["AUTH_RATE_LIMIT_WINDOW_SECONDS"] = 60

    for _ in range(3):
        resp = _login(client, "rl_user", password="Errada123")
        assert resp.status_code == 200

    blocked = _login(client, "rl_user", password="Errada123")
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_profile_validation_and_location_ownership_idor(app, client):
    u1 = _create_user("perfil1")
    u2 = _create_user("perfil2")
    loc2 = Location(
        name="Local Privado U2",
        latitude=38.0,
        longitude=-9.0,
        elevation=10.0,
        timezone="Europe/Lisbon",
        user_id=u2.id,
    )
    db.session.add(loc2)
    db.session.commit()

    _login(client, "perfil1")

    # Tentar apagar ou definir como padrão a localização de outro utilizador -> 403
    resp_del = client.post(
        "/config/", data={"action": "delete_location", "location_id": str(loc2.id)}
    )
    assert resp_del.status_code == 403
    resp_def = client.post(
        "/config/", data={"action": "set_default_location", "location_id": str(loc2.id)}
    )
    assert resp_def.status_code == 403

    # URL Telescopius inválido é rejeitado
    resp_url = client.post(
        "/config/",
        data={"username": "perfil1", "email": u1.email, "telescopius_url": "ftp://mau"},
        follow_redirects=True,
    )
    assert "URL do Telescopius inválido" in resp_url.get_data(as_text=True)


def test_gallery_associate_idor_and_avatar_idor(app, client, tmp_path):
    u1 = _create_user("dono_img")
    u2 = _create_user("dono_obs")

    img = GalleryImage(
        filename="m31.jpg", title="M31", filepath=str(tmp_path / "m31.jpg"), user_id=u1.id
    )
    obs2 = Observation(target="M42", user_id=u2.id)
    u2.avatar_filename = "user_2_avatar.png"
    db.session.add_all([img, obs2])
    db.session.commit()

    _login(client, "dono_img")

    # Não pode associar a sua imagem a uma observação de outro utilizador
    resp_assoc = client.post(
        "/gallery/",
        data={"action": "associate", "image_ids": [str(img.id)], "observation_id": str(obs2.id)},
    )
    assert resp_assoc.status_code == 403
    stored_img = db.session.get(GalleryImage, img.id)
    assert stored_img is not None and stored_img.observation_id is None

    # Não pode pedir o avatar de outro utilizador
    resp_avatar = client.get("/config/avatar/user_2_avatar.png")
    assert resp_avatar.status_code == 403


# ---------------------------------------------------------------------------
# M-02 / M-09 / M-10 / M-14 / M-17: paginação, cache TTL, Seestar, erros genéricos
# ---------------------------------------------------------------------------
def test_astrometry_pagination_and_filters(app, client, tmp_path):
    user = _create_user("astro_pag")
    for idx in range(15):
        img = GalleryImage(
            filename=f"img_{idx}.jpg",
            title=f"Img {idx}",
            filepath=str(tmp_path / f"img_{idx}.jpg"),
            user_id=user.id,
            plate_solved=(idx % 2 == 0),
        )
        db.session.add(img)
        db.session.flush()
        db.session.add(
            PlateSolveAttempt(
                image_id=img.id,
                user_id=user.id,
                image_path=img.filepath,
                filename=img.filename,
                method="ASTAP",
                attempt_order=1,
                status="SUCESSO" if idx % 2 == 0 else "FALHOU",
            )
        )
    db.session.commit()

    _login(client, "astro_pag")
    resp = client.get("/astrometry/?unsolved_page=1&solved_page=1&page=2&method=ASTAP")
    assert resp.status_code == 200
    assert "Histórico de Tentativas" in resp.get_data(as_text=True)


def test_weather_uses_external_cache_within_ttl(app, client):
    _create_user("weather_cache")
    _login(client, "weather_cache")
    future_utc = (datetime.now(UTC) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:00")
    payload = {
        "hourly": {
            "time": [future_utc],
            "temperature_2m": [16.0],
            "relative_humidity_2m": [60],
            "pressure_msl": [1016.0],
            "dew_point_2m": [8.0],
            "wind_speed_10m": [5.0],
            "cloud_cover": [0],
        }
    }
    mock_resp = MagicMock()
    mock_resp.json.return_value = payload

    with patch("app.weather.routes.safe_get", return_value=mock_resp) as mock_get:
        r1 = client.get("/weather/api_data")
        r2 = client.get("/weather/api_data")

    assert r1.status_code == 200 and r1.get_json()["cached"] is False
    assert r2.status_code == 200 and r2.get_json()["cached"] is True
    assert mock_get.call_count == 1
    assert ExternalCacheService.get("weather:38.722:-9.139") is not None


def test_ephemeris_tle_and_mpc_cache_respect_ttl(tmp_path, monkeypatch):
    import app.ephemeris.service as service

    monkeypatch.setattr(service, "DATA_PATH", str(tmp_path))
    stations = tmp_path / "stations.txt"
    stations.write_text(
        "ISS (ZARYA)\n"
        "1 25544U 98067A   26200.50000000  .00016717  00000-0  10270-3 0  9005\n"
        "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537\n"
    )
    assert _is_file_fresh(stations, 3600) is True

    with patch.object(
        service.loader, "download", side_effect=AssertionError("não deve descarregar")
    ):
        sat = get_iss()
    assert sat is not None

    comets = tmp_path / "comets_bright.txt"
    comets.write_text("vazio\n")
    with patch("app.ephemeris.service.update_mpc_data", side_effect=AssertionError("em cache")):
        assert get_mpc_body("inexistente") == (None, None)


def test_seestar_endpoints_integrated_and_generic_error(app, client):
    # As operações Seestar controlam hardware físico: exigem privilégios de admin.
    _create_user("seestar_user", is_admin=True)
    _login(client, "seestar_user")

    with (
        patch(
            "app.backup.routes.get_runtime_config",
            side_effect=lambda k, d=None: "192.168.1.50" if k == "SEESTAR_HOST" else d,
        ),
        patch("app.backup.routes.SeestarController.get_status", return_value={"connected": True}),
    ):
        resp = client.get("/backup/seestar/status")
    assert resp.status_code == 200
    assert resp.get_json()["connected"] is True

    with patch("app.backup.routes.get_runtime_config", return_value=""):
        bad_host = client.get("/backup/seestar/status")
    assert bad_host.status_code == 400

    with (
        patch(
            "app.backup.routes.get_runtime_config",
            side_effect=lambda k, d=None: "192.168.1.50" if k == "SEESTAR_HOST" else d,
        ),
        patch("app.backup.routes.SeestarController.park", return_value=True),
    ):
        act = client.post(
            "/backup/seestar/action",
            json={"action": "park"},
        )
    assert act.status_code == 200
    assert act.get_json()["ok"] is True


def test_seestar_and_backup_endpoints_require_admin(app, client):
    """Utilizadores não-admin não podem disparar backup nem controlar o telescópio."""
    _create_user("plain_user", is_admin=False)
    _login(client, "plain_user")

    with patch(
        "app.backup.routes.get_runtime_config",
        side_effect=lambda k, d=None: "192.168.1.50" if k == "SEESTAR_HOST" else d,
    ):
        status = client.get("/backup/seestar/status")
        action = client.post("/backup/seestar/action", json={"action": "park"})

    assert status.status_code == 403
    assert action.status_code == 403


def test_generic_error_messages_do_not_leak_exceptions(app, client):
    _create_user("err_user")
    _login(client, "err_user")

    with patch("app.weather.routes.safe_get", side_effect=RuntimeError("segredo-interno-db")):
        resp = client.get("/weather/api_data")
    assert resp.status_code == 500
    assert "segredo-interno-db" not in resp.get_data(as_text=True)

    with patch(
        "app.telescopius.routes.safe_get", side_effect=RuntimeError("detalhe-stack-privado")
    ):
        resp_tele = client.get("/telescopius/proxy")
    assert resp_tele.status_code == 502
    assert "detalhe-stack-privado" not in resp_tele.get_data(as_text=True)


def test_dead_code_removed():
    import app.astrometry.routes as astro_routes

    assert not hasattr(astro_routes, "solve_online")
    assert not hasattr(GalleryImage, "thumb_path")


# ---------------------------------------------------------------------------
# M-12 / M-15 / M-13: udisks2 sem sudo e migração Alembic ponta-a-ponta
# ---------------------------------------------------------------------------
def test_udisks2_mount_and_unmount_preferred_over_sudo(app, tmp_path):
    mount_dir = tmp_path / "media_seestar"
    mount_dir.mkdir()

    def fake_which(name):
        return "/usr/bin/udisksctl" if name == "udisksctl" else None

    with (
        patch("app.backup.routes._resolve_block_device_for_mount", return_value="/dev/sdb1"),
        patch("app.backup.routes.shutil.which", side_effect=fake_which),
    ):
        cmd = _build_unmount_command(str(mount_dir))
    assert cmd == ["udisksctl", "unmount", "-b", "/dev/sdb1", "--no-user-interaction"]

    with (
        patch("app.backup.routes.Path.is_dir", side_effect=[False, True, True]),
        patch("app.backup.routes.Path.iterdir", return_value=[tmp_path / "Seestar"]),
        patch("app.backup.routes.Path.resolve", return_value=Path("/dev/sdb1")),
        patch("app.backup.routes.shutil.which", side_effect=fake_which),
        patch(
            "app.backup.routes.subprocess.run",
            return_value=SimpleNamespace(
                returncode=0, stdout=f"Mounted /dev/sdb1 at {mount_dir}.\n"
            ),
        ),
    ):
        mnt, by_us = detect_seestar_usb()
    assert mnt == str(mount_dir)
    assert by_us is True


def test_is_safe_device_path_normalizes_separators(monkeypatch):
    # Num host Windows os caminhos resolvidos são representados com "\"; a
    # validação normaliza os separadores antes de verificar os caracteres
    # permitidos, pelo que o caminho do dispositivo é aceite em qualquer
    # plataforma (regressão da falha do job Windows no CI).
    from app.backup.routes import _is_safe_device_path

    monkeypatch.setattr(Path, "resolve", lambda self, **kw: Path("/dev/sdb1"))
    assert _is_safe_device_path("/dev/sdb1") is True
    # Caminhos com caracteres fora da lista continua a ser rejeitados.
    monkeypatch.setattr(Path, "resolve", lambda self, **kw: Path("/dev/sdb;1"))
    assert _is_safe_device_path("/dev/sdb;1") is False


def test_alembic_upgrade_head_etapa3(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "etapa3_mig.db"
        import config

        monkeypatch.setenv("APP_ENV", "testing")
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
        monkeypatch.setenv("SECRET_KEY", "test-secret")
        monkeypatch.setattr(config.TestingConfig, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_path}")
        mig_app = create_app("testing")
        with mig_app.app_context():
            upgrade()
            insp = inspect(db.engine)
            assert insp.has_table("background_jobs")
            assert insp.has_table("external_cache")
            gallery_cols = {c["name"] for c in insp.get_columns("gallery_images")}
            assert "thumb_path" not in gallery_cols
            # Pipeline de cópia em duas fases (migração d4e5f6a7b8c9)
            assert insp.has_table("backup_sessions")
            assert {
                "sha256",
                "file_size",
                "file_mtime",
                "upload_status",
                "upload_session_id",
                "remote_path",
                "uploaded_at",
                "verified_at",
                "purged_at",
            } <= gallery_cols
            # Centralização da configuração (migração e5f6a7b8c9d0): a tabela
            # app_configs foi renomeada para system_settings.
            assert insp.has_table("system_settings")
            assert not insp.has_table("app_configs")
            # No Windows os ficheiros abertos não podem ser apagados: é preciso
            # libertar a ligação à SQLite antes de o diretório temporário ser
            # limpo pelo contexto (evita o WinError 32 na limpeza).
            db.engine.dispose()


def test_rename_app_configs_preserves_data(monkeypatch):
    """A migração de rename preserva as chaves existentes em ``system_settings``.

    Simula uma base de dados antiga (tabela ``app_configs`` com dados, carimbo
    na revisão anterior) e verifica que o ``flask db upgrade`` renomeia a
    tabela sem perder nenhuma chave — o cenário real de atualização da RPi.
    """
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "rename_mig.db"
        import config

        monkeypatch.setenv("APP_ENV", "testing")
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
        monkeypatch.setenv("SECRET_KEY", "test-secret")
        monkeypatch.setattr(config.TestingConfig, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_path}")

        # Esquema antigo: apenas a tabela app_configs com dados de configuração.
        import sqlite3

        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE app_configs (key VARCHAR(128) PRIMARY KEY, value VARCHAR(512))")
        conn.execute("INSERT INTO app_configs VALUES ('SEESTAR_HOST', '192.168.88.142')")
        conn.execute("INSERT INTO app_configs VALUES ('RCLONE_REMOTE', 'gdrive:astrotools')")
        conn.commit()
        conn.close()

        # Carimba a revisão anterior à do rename e aplica o upgrade completo.
        from flask_migrate import stamp

        mig_app = create_app("testing")
        with mig_app.app_context():
            # Nota: em Flask-Migrate 4.x o primeiro argumento de stamp() é o
            # diretório das migrações; a revisão vai em ``revision=``.
            stamp(revision="d4e5f6a7b8c9")
            upgrade()
            insp = inspect(db.engine)
            assert insp.has_table("system_settings")
            assert not insp.has_table("app_configs")
            rows = dict(
                db.session.execute(db.text("SELECT key, value FROM system_settings")).fetchall()
            )
            assert rows == {
                "SEESTAR_HOST": "192.168.88.142",
                "RCLONE_REMOTE": "gdrive:astrotools",
            }
            # No Windows os ficheiros abertos não podem ser apagados: a sessão
            # mantém uma ligação reservada no pool que o engine.dispose() não
            # liberta, pelo que é preciso fechar a sessão primeiro e só depois
            # descartar o engine (evita o WinError 32 na limpeza do tmp).
            db.session.close()
            db.engine.dispose()
