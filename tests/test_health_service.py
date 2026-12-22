# SPDX-License-Identifier: GPL-2.0-only
"""Testes do relatório de saúde do servidor (funções puras + cartão admin)."""

from unittest.mock import patch

from app import db
from app.health.service import _file_age, _verdict
from app.models import User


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
    assert any("Disco cheio" in r for r in verdict["reasons"])


def test_verdict_red_when_kernel_missing():
    verdict = _verdict(_base_health(kernel={"exists": False}))
    assert verdict["level"] == "red"
    assert any("DE440" in r for r in verdict["reasons"])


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
