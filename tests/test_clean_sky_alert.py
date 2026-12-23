# SPDX-License-Identifier: GPL-2.0-only
"""Testes do alerta de céu limpo (R1-7)."""

from unittest.mock import patch

from app.jobs import BackgroundJobService
from app.tonight.alerts import (
    JOB_LOCK_KEY,
    build_alert_message,
    evaluate_tonight,
    run_clean_sky_alert,
)


def _tonight(level="green", avg_clouds=10):
    """Helper para construir um agregado 'Esta Noite' mínimo."""
    return {
        "location": {"name": "Lisboa (Default)", "lat": 38.7223, "lon": -9.1393},
        "dark": {"start": "21:30", "end": "06:10", "hours": 8.7},
        "moon": {"illumination": 12},
        "verdict": {"level": level, "label": "x", "reasons": ["Céu desimpedido."]},
        "weather": {"avg_clouds": avg_clouds},
    }


# --- evaluate_tonight ---------------------------------------------------------


def test_evaluate_green_below_threshold():
    assert evaluate_tonight(_tonight("green", 10), 25) is True


def test_evaluate_green_above_threshold():
    assert evaluate_tonight(_tonight("green", 40), 25) is False


def test_evaluate_yellow_never_alerts():
    assert evaluate_tonight(_tonight("yellow", 5), 25) is False


def test_evaluate_without_cloud_data_is_safe():
    assert evaluate_tonight(_tonight("green", None), 25) is False
    assert evaluate_tonight(None, 25) is False


# --- run_clean_sky_alert ------------------------------------------------------


def test_alert_disabled_does_not_evaluate(app):
    """Com CLEAN_SKY_ALERT_ENABLED desactivado, nada é avaliado nem enviado."""
    with app.app_context():
        with patch("app.tonight.service.build_tonight") as mock_build:
            result = run_clean_sky_alert(enabled=False)
    assert result["status"] == "disabled"
    mock_build.assert_not_called()


def test_alert_sent_when_green(app):
    """Veredicto verde com nuvens abaixo do limiar envia notificação ntfy."""
    with app.app_context():
        with (
            patch("app.tonight.service.build_tonight", return_value=_tonight("green", 8)),
            patch("app.tonight.alerts.send_ntfy", return_value=True) as mock_ntfy,
        ):
            result = run_clean_sky_alert(enabled=True, cloud_threshold=25, ntfy_topic="topico-x")
    assert result["status"] == "sent"
    mock_ntfy.assert_called_once()
    assert "noite propícia" in mock_ntfy.call_args[0][0].lower()


def test_alert_not_sent_when_yellow(app):
    """Veredicto amarelo não envia notificação."""
    with app.app_context():
        with (
            patch("app.tonight.service.build_tonight", return_value=_tonight("yellow", 8)),
            patch("app.tonight.alerts.send_ntfy", return_value=False) as mock_ntfy,
        ):
            result = run_clean_sky_alert(enabled=True, cloud_threshold=25, ntfy_topic="topico-x")
    assert result["status"] == "no_alert"
    mock_ntfy.assert_not_called()


def test_alert_dedup_per_day(app):
    """Segunda execução no mesmo dia é ignorada (dedup via cache externa)."""
    with app.app_context():
        with (
            patch("app.tonight.service.build_tonight", return_value=_tonight("green", 8)),
            patch("app.tonight.alerts.send_ntfy", return_value=True) as mock_ntfy,
        ):
            first = run_clean_sky_alert(enabled=True, ntfy_topic="topico-x")
            second = run_clean_sky_alert(enabled=True, ntfy_topic="topico-x")
    assert first["status"] == "sent"
    assert second["status"] == "skipped"
    assert mock_ntfy.call_count == 1


def test_alert_lock_blocks_concurrent_run(app):
    """Lock atómico impede uma segunda execução concorrente."""
    with app.app_context():
        job = BackgroundJobService.acquire(job_type="clean_sky_alert", resource_key=JOB_LOCK_KEY)
        assert job is not None
        result = run_clean_sky_alert(enabled=True, ntfy_topic="topico-x")
    assert result["status"] == "skipped"
    assert "lock" in result["detail"].lower()


def test_alert_message_includes_key_data():
    """A mensagem de notificação inclui local, janela escura e nuvens."""
    msg = build_alert_message(_tonight("green", 8))
    assert "Lisboa" in msg
    assert "21:30" in msg
    assert "8%" in msg
