# SPDX-License-Identifier: GPL-2.0-only
"""Testes do monitor de saúde (R3-3): scripts/healthcheck.py.

O nome do script tem hífen, por isso é carregado via importlib.
"""

import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "healthcheck.py"


@pytest.fixture
def healthcheck():
    spec = importlib.util.spec_from_file_location("healthcheck_script", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- checks individuais ------------------------------------------------------


def test_systemd_check_ignores_missing_systemctl(healthcheck):
    """Sem systemctl (dev local), o check systemd é ignorado (não falha)."""
    with patch.object(subprocess, "run", side_effect=FileNotFoundError("systemctl não existe")):
        ok, detail = healthcheck.check_systemd_service()
    assert ok is True
    assert "indisponível" in detail


def test_systemd_check_detects_inactive_service(healthcheck):
    result = subprocess.CompletedProcess(args=[], returncode=3, stdout="failed\n", stderr="")
    with patch.object(subprocess, "run", return_value=result):
        ok, detail = healthcheck.check_systemd_service()
    assert ok is False
    assert "failed" in detail


def test_http_check_ok(healthcheck):
    class FakeResponse:
        status_code = 200

    with patch("requests.get", return_value=FakeResponse()):
        ok, detail = healthcheck.check_http()
    assert ok is True
    assert "200" in detail


def test_http_check_failure(healthcheck):
    import requests

    with patch("requests.get", side_effect=requests.ConnectionError("ligação recusada")):
        ok, detail = healthcheck.check_http()
    assert ok is False
    assert "falhou" in detail


def test_http_check_health_json_green(healthcheck):
    class FakeResponse:
        status_code = 200

        def json(self):
            return {"verdict": {"level": "green", "reasons": []}}

    with patch("requests.get", return_value=FakeResponse()) as mock_get:
        ok, detail = healthcheck.check_http()
    assert ok is True
    assert "health.json" in detail
    assert "green" in detail
    assert "/health.json" in mock_get.call_args[0][0]


def test_http_check_health_json_red_falha(healthcheck):
    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "verdict": {
                    "level": "red",
                    "reasons": [{"text": "Disco crítico"}],
                }
            }

    with patch("requests.get", return_value=FakeResponse()):
        ok, detail = healthcheck.check_http()
    assert ok is False
    assert "vermelha" in detail
    assert "Disco crítico" in detail


def test_http_check_recua_para_login_quando_health_404(healthcheck):
    class Fake404:
        status_code = 404

    class FakeLogin:
        status_code = 200

    with patch("requests.get", side_effect=[Fake404(), FakeLogin()]) as mock_get:
        ok, detail = healthcheck.check_http()
    assert ok is True
    assert "/auth/login" in detail
    assert mock_get.call_count == 2


# --- fluxo principal (main) --------------------------------------------------


def test_main_ok_when_healthy(healthcheck, app):
    with (
        patch.object(healthcheck, "create_app", return_value=app),
        patch.object(healthcheck, "check_systemd_service", return_value=(True, "active")),
        patch.object(healthcheck, "check_http", return_value=(True, "GET → 200")),
        patch.object(healthcheck, "notify") as mock_notify,
    ):
        code = healthcheck.main()
    assert code == 0
    mock_notify.assert_not_called()


def test_main_failure_notifies_once_per_hour(healthcheck, app):
    """Falha notificada uma única vez (dedup de 1 h); segunda execução é silenciosa."""
    with (
        patch.object(healthcheck, "create_app", return_value=app),
        patch.object(
            healthcheck, "check_systemd_service", return_value=(False, "systemctl: failed")
        ),
        patch.object(healthcheck, "check_http", return_value=(False, "GET falhou")),
        patch.object(healthcheck, "notify") as mock_notify,
    ):
        first = healthcheck.main()
        second = healthcheck.main()
    assert first == 1
    assert second == 1
    assert mock_notify.call_count == 1


def test_main_sends_recovery_notification(healthcheck, app):
    """Depois de uma falha, a recuperação é notificada uma única vez."""
    with (
        patch.object(healthcheck, "create_app", return_value=app),
        patch.object(healthcheck, "check_systemd_service", return_value=(False, "failed")),
        patch.object(healthcheck, "check_http", return_value=(False, "GET falhou")),
        patch.object(healthcheck, "notify"),
    ):
        assert healthcheck.main() == 1  # estado passa a "down"

    with (
        patch.object(healthcheck, "create_app", return_value=app),
        patch.object(healthcheck, "check_systemd_service", return_value=(True, "active")),
        patch.object(healthcheck, "check_http", return_value=(True, "GET → 200")),
        patch.object(healthcheck, "notify") as mock_notify,
    ):
        code = healthcheck.main()
    assert code == 0
    assert mock_notify.call_count == 1
    # Assinatura: notify(app, message, title)
    assert "recuperou" in mock_notify.call_args[0][1].lower()
