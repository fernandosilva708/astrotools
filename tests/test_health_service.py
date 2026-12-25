# SPDX-License-Identifier: GPL-2.0-only
"""Testes do relatório de saúde do servidor (funções puras + cartão admin)."""

from datetime import datetime, timedelta
from unittest.mock import patch

from app import db
from app.health.service import (
    _database_size,
    _disk_usage,
    _file_age,
    _jobs_snapshot,
    _verdict,
    build_health_report,
)
from app.jobs import BackgroundJobService
from app.models import BackgroundJob, User


def _base_health(**overrides):
    """Payload de saúde saudável por defeito, com substituições pontuais."""
    report = {
        "disk": {"percent": 20.0},
        "kernel": {"exists": True},
        "tle": {"exists": True, "age_hours": 1.0},
        "jobs": {"stale_running": 0},
        "backup": {"last_run": "22/12 03:00"},
    }
    for section, values in overrides.items():
        report[section].update(values)
    return report


def test_file_age_missing_file(tmp_path):
    result = _file_age(tmp_path / "nao_existe.bsp")
    assert result == {"exists": False, "age_hours": None, "age_days": None}


def test_file_age_existing_file(tmp_path):
    ficheiro = tmp_path / "de440.bsp"
    ficheiro.write_bytes(b"x")
    result = _file_age(ficheiro)
    assert result["exists"] is True
    assert result["age_hours"] < 1.0


def test_verdict_green_when_healthy():
    verdict = _verdict(_base_health())
    assert verdict["level"] == "green"


def test_verdict_red_when_disk_critical():
    verdict = _verdict(_base_health(disk={"percent": 95.0}))
    assert verdict["level"] == "red"
    # Razões são dicts i18n ({text, key, vars}); rótulo e chave também presentes.
    assert any("Disco cheio" in r["text"] for r in verdict["reasons"])
    assert verdict["label"] == "Servidor com problemas"
    assert verdict["label_key"] == "health_verdict_red"


def test_verdict_red_when_kernel_missing():
    verdict = _verdict(_base_health(kernel={"exists": False}))
    assert verdict["level"] == "red"
    assert any("DE440" in r["text"] for r in verdict["reasons"])


def test_verdict_red_when_stale_jobs():
    verdict = _verdict(_base_health(jobs={"stale_running": 1}))
    assert verdict["level"] == "red"


def test_verdict_yellow_when_disk_warning():
    verdict = _verdict(_base_health(disk={"percent": 80.0}))
    assert verdict["level"] == "yellow"


def test_verdict_yellow_when_tle_stale():
    verdict = _verdict(_base_health(tle={"age_hours": 30.0}))
    assert verdict["level"] == "yellow"


def test_verdict_yellow_when_no_backup():
    verdict = _verdict(_base_health(backup={"last_run": None}))
    assert verdict["level"] == "yellow"


def _make_admin(app) -> None:
    with app.app_context():
        admin = User(username="admin_health", email="admin_health@example.com")
        admin.set_password("pass123")
        admin.is_admin = True
        db.session.add(admin)
        db.session.commit()


def _fake_health() -> dict:
    return {
        "generated_at": "2026-12-22T20:00:00+00:00",
        "jobs": {"jobs": [], "stale_running": 0},
        "backup": {
            "running": False,
            "last_result": "Sucesso: 12 ficheiros.",
            "last_run": "22/12 03:00",
        },
        "disk": {"total_gb": 500.0, "used_gb": 100.0, "free_gb": 400.0, "percent": 20.0},
        "kernel": {"exists": True, "age_hours": 10.0, "age_days": 0.4},
        "tle": {"exists": True, "age_hours": 1.0, "age_days": 0.0, "fresh": True},
        "database": {"type": "sqlite", "size_mb": 12.3},
        "verdict": {"level": "green", "reasons": ["Todos os serviços saudáveis."]},
    }


def test_health_card_visible_to_admin(client, app):
    """O cartão de saúde aparece apenas para utilizadores administradores."""
    _make_admin(app)
    client.post("/auth/login", data={"username": "admin_health", "password": "pass123"})

    with (
        patch("app.tonight.service.build_tonight", return_value=None),
        patch("app.health.service.build_health_report", return_value=_fake_health()),
    ):
        resp = client.get("/")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert "Saúde do Servidor" in body
    assert "12.3 MB" in body
    assert "Todos os serviços saudáveis." in body


def test_health_card_hidden_from_non_admin(client, app):
    """Utilizadores normais não veem o cartão de saúde."""
    _make_admin(app)
    with app.app_context():
        normal = User(username="normal_health", email="normal_health@example.com")
        normal.set_password("pass123")
        db.session.add(normal)
        db.session.commit()

    client.post("/auth/login", data={"username": "normal_health", "password": "pass123"})

    with (
        patch("app.tonight.service.build_tonight", return_value=None),
        patch("app.health.service.build_health_report", return_value=_fake_health()) as mock_h,
    ):
        resp = client.get("/")
    assert resp.status_code == 200
    assert "Saúde do Servidor" not in resp.data.decode()
    mock_h.assert_not_called()


def test_disk_usage_reports_numbers(app):
    """``_disk_usage`` devolve totais em GB e percentagem (caminho feliz)."""
    with app.app_context():
        report = _disk_usage()
    assert report["total_gb"] is not None
    assert report["percent"] is not None
    assert 0.0 <= report["percent"] <= 100.0


def test_disk_usage_swallows_os_error(app, monkeypatch):
    """``shutil.disk_usage`` em falha degrada para valores None sem rebentar."""
    import shutil

    def boom(path):
        raise OSError("sem acesso")

    monkeypatch.setattr(shutil, "disk_usage", boom)
    with app.app_context():
        report = _disk_usage()
    assert report == {
        "total_gb": None,
        "used_gb": None,
        "free_gb": None,
        "percent": None,
    }


def test_database_size_sqlite_file(app, tmp_path, monkeypatch):
    """BD SQLite existente reporta o tamanho em MB."""
    db_file = tmp_path / "medicao.db"
    db_file.write_bytes(b"0" * 2_000_000)
    monkeypatch.setitem(app.config, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_file}")
    with app.app_context():
        report = _database_size()
    assert report["type"] == "sqlite"
    assert report["size_mb"] == 2.0


def test_database_size_missing_file_and_external(app, tmp_path, monkeypatch):
    """Ficheiro ausente → size_mb None; URI não-SQLite → type external."""
    monkeypatch.setitem(
        app.config, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{tmp_path / 'nao_existe.db'}"
    )
    with app.app_context():
        report = _database_size()
    assert report == {"type": "sqlite", "size_mb": None}

    monkeypatch.setitem(app.config, "SQLALCHEMY_DATABASE_URI", "postgresql://user@host/db")
    with app.app_context():
        report = _database_size()
    assert report == {"type": "external", "size_mb": None}


def test_jobs_snapshot_flags_stale_heartbeats(app):
    """``_jobs_snapshot`` conta heartbeats caducados e formata o último resultado."""
    now = datetime.now()
    stale_cutoff = BackgroundJobService.DEFAULT_STALE_SECONDS
    with app.app_context():
        db.session.add_all(
            [
                BackgroundJob(
                    job_type="backup",
                    resource_key="backup:global",
                    status="running",
                    running=True,
                    heartbeat_at=now - timedelta(seconds=stale_cutoff + 60),
                    last_result="a correr",
                    last_run_at=now - timedelta(minutes=5),
                ),
                BackgroundJob(
                    job_type="seestar_wifi",
                    resource_key="seestar_wifi:global",
                    status="running",
                    running=True,
                    heartbeat_at=now - timedelta(seconds=30),
                    last_result="a transferir",
                ),
                BackgroundJob(
                    job_type="solve",
                    resource_key="solve:1",
                    status="idle",
                    running=False,
                ),
            ]
        )
        db.session.commit()

        snapshot = _jobs_snapshot()

    assert snapshot["stale_running"] == 1
    assert len(snapshot["jobs"]) == 3
    by_key = {j["resource_key"]: j for j in snapshot["jobs"]}
    stale = by_key["backup:global"]
    assert stale["stale"] is True
    assert stale["heartbeat_age_min"] is not None and stale["heartbeat_age_min"] > 60
    assert stale["last_run"] is not None  # formatado como "dd/mm HH:MM"
    fresh = by_key["seestar_wifi:global"]
    assert fresh["stale"] is False
    idle = by_key["solve:1"]
    assert idle["running"] is False
    assert idle["heartbeat_age_min"] is None  # sem heartbeat → None


def test_build_health_report_structure(app, monkeypatch, tmp_path):
    """``build_health_report`` agrega todos os subsistemas num único dict."""
    monkeypatch.setattr("app.health.service.get_ephemeris_data_dir", lambda create=False: tmp_path)
    with app.app_context():
        report = build_health_report()

    assert report["generated_at"]
    assert report["kernel"]["exists"] is False  # tmp_path vazio → sem DE440
    assert report["tle"]["exists"] is False
    assert report["tle"]["fresh"] is False
    assert report["disk"]["percent"] is not None
    assert report["database"]["type"] in {"sqlite", "external"}
    assert report["jobs"]["stale_running"] == 0
    # Sem kernel DE440 o veredicto tem de ser vermelho.
    assert report["verdict"]["level"] == "red"
    assert any("DE440" in r["text"] for r in report["verdict"]["reasons"])
