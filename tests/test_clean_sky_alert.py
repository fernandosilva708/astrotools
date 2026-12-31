# SPDX-License-Identifier: GPL-2.0-only
"""Testes do alerta de céu limpo (R1-7)."""

import smtplib
from unittest.mock import MagicMock, patch

from app import db
from app.jobs import BackgroundJobService
from app.models import BackupSession
from app.tonight.alerts import (
    JOB_LOCK_KEY,
    build_alert_message,
    check_backup_failures,
    evaluate_tonight,
    load_alert_config,
    run_clean_sky_alert,
    send_email,
    send_ntfy,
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


# --- send_ntfy ----------------------------------------------------------------


def test_send_ntfy_success_builds_url_and_headers():
    """Publicação ntfy monta o URL a partir do base_url e devolve True."""
    response = MagicMock()
    response.raise_for_status = MagicMock()
    with patch("app.tonight.alerts.requests.post", return_value=response) as mock_post:
        ok = send_ntfy("corpo", "topico", "https://ntfy.sh/", "AstroTools")
    assert ok is True
    url = mock_post.call_args[0][0]
    assert url == "https://ntfy.sh/topico"
    assert mock_post.call_args.kwargs["headers"]["Title"] == "AstroTools"


def test_send_ntfy_returns_false_on_error():
    """Falha de rede/HTTP é capturada e devolve False."""
    with patch("app.tonight.alerts.requests.post", side_effect=OSError("sem rede")):
        assert send_ntfy("corpo", "topico", "https://ntfy.sh", "Titulo") is False


# --- send_email ---------------------------------------------------------------


def _smtp_server_mock(starttls_error=None, send_error=None):
    """Cria um mock de servidor SMTP dentro de um context manager."""
    server = MagicMock()
    server.__enter__.return_value = server
    if starttls_error is not None:
        server.starttls.side_effect = starttls_error
    if send_error is not None:
        server.send_message.side_effect = send_error
    return server


def test_send_email_requires_full_config():
    """Sem destinatário/remetente/host o envio é recusado."""
    assert send_email("msg", {}) is False
    assert send_email("msg", {"to": "d@e.f"}) is False
    assert send_email("msg", {"to": "d@e.f", "from": "o@e.f"}) is False


def test_send_email_success_with_login_and_starttls():
    """Envio completo: STARTTLS, autenticação e send_message."""
    cfg = {
        "to": "dest@example.com",
        "from": "origem@example.com",
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "user": "utilizador",
        "password": "palavra-passe",
        "start_tls": True,
    }
    server = _smtp_server_mock()
    with patch("app.tonight.alerts.smtplib.SMTP", return_value=server) as mock_smtp:
        assert send_email("corpo", cfg) is True
    mock_smtp.assert_called_once_with("smtp.example.com", 587, timeout=20)
    server.starttls.assert_called_once()
    server.login.assert_called_once_with("utilizador", "palavra-passe")
    server.send_message.assert_called_once()


def test_send_email_tolerates_missing_starttls():
    """Servidor sem STARTTLS continua o envio sem falhar."""
    cfg = {"to": "d@e.f", "from": "o@e.f", "smtp_host": "smtp.e.f", "start_tls": True}
    server = _smtp_server_mock(starttls_error=smtplib.SMTPNotSupportedError("sem STARTTLS"))
    with patch("app.tonight.alerts.smtplib.SMTP", return_value=server):
        assert send_email("corpo", cfg) is True
    server.send_message.assert_called_once()
    server.login.assert_not_called()


def test_send_email_returns_false_on_smtp_error():
    """Erro no SMTP é capturado e devolve False."""
    cfg = {"to": "d@e.f", "from": "o@e.f", "smtp_host": "smtp.e.f", "start_tls": False}
    server = _smtp_server_mock(send_error=OSError("ligação recusada"))
    with patch("app.tonight.alerts.smtplib.SMTP", return_value=server):
        assert send_email("corpo", cfg) is False


# --- run_clean_sky_alert: canais e erros --------------------------------------


def test_alert_sent_via_email(app):
    """Com email_cfg e sem tópico ntfy, a notificação segue por email."""
    email_cfg = {"to": "x@y.z", "from": "a@b.c", "smtp_host": "smtp.x", "smtp_port": 587}
    with app.app_context():
        with (
            patch("app.tonight.service.build_tonight", return_value=_tonight("green", 8)),
            patch("app.tonight.alerts.send_email", return_value=True) as mock_email,
        ):
            result = run_clean_sky_alert(enabled=True, email_cfg=email_cfg)
    assert result["status"] == "sent"
    assert "email" in result["detail"]
    mock_email.assert_called_once()


def test_alert_without_channel_reports_failure(app):
    """Sem canal configurado o alerta é avaliado mas o envio falha."""
    with app.app_context():
        with patch("app.tonight.service.build_tonight", return_value=_tonight("green", 8)):
            result = run_clean_sky_alert(enabled=True)
    assert result["status"] == "send_failed"
    assert "falhou" in result["detail"]


def test_alert_error_when_build_fails(app):
    """Excepção na avaliação devolve status 'error' sem deixar lock pendurado."""
    with app.app_context():
        with patch("app.tonight.service.build_tonight", side_effect=RuntimeError("falha")):
            result = run_clean_sky_alert(enabled=True, ntfy_topic="t")
    assert result["status"] == "error"
    assert "falha" in result["detail"]
    # O lock foi libertado: uma nova execução já não é "skipped" por lock.
    with app.app_context():
        with patch("app.tonight.service.build_tonight", return_value=_tonight("yellow", 8)):
            again = run_clean_sky_alert(enabled=True, ntfy_topic="t")
    assert again["status"] == "no_alert"


# --- load_alert_config ---------------------------------------------------------


def test_load_alert_config_defaults(app):
    """Por omissão o alerta está desactivado e sem canal de email."""
    cfg = load_alert_config(app)
    assert cfg["enabled"] is False
    assert cfg["cloud_threshold"] == 25
    assert cfg["ntfy_topic"] is None
    assert cfg["email_cfg"] is None


def test_load_alert_config_with_email_and_ntfy(app):
    """Configuração completa reflecte os valores da app no dicionário devolvido."""
    app.config["CLEAN_SKY_ALERT_ENABLED"] = "1"
    app.config["CLEAN_SKY_CLOUD_THRESHOLD"] = "40"
    app.config["NTFY_TOPIC"] = "topico-teste"
    app.config["NTFY_BASE_URL"] = "https://ntfy.local"
    app.config["ALERT_EMAIL_TO"] = "dest@ex.com"
    app.config["ALERT_EMAIL_FROM"] = "origem@ex.com"
    app.config["SMTP_HOST"] = "smtp.ex.com"
    app.config["SMTP_PORT"] = 465
    app.config["SMTP_USER"] = "user"
    app.config["SMTP_PASSWORD"] = "pass"
    app.config["SMTP_START_TLS"] = "0"

    cfg = load_alert_config(app)
    assert cfg["enabled"] is True
    assert cfg["cloud_threshold"] == 40
    assert cfg["ntfy_topic"] == "topico-teste"
    assert cfg["ntfy_base_url"] == "https://ntfy.local"
    assert cfg["email_cfg"]["to"] == "dest@ex.com"
    assert cfg["email_cfg"]["smtp_port"] == 465
    assert cfg["email_cfg"]["start_tls"] is False


def test_check_backup_failures_notifica_uma_vez(app):
    """Falhas recentes de backup são notificadas uma única vez (dedup)."""
    app.config["NTFY_TOPIC"] = "alertas-teste"
    with app.app_context():
        failed = BackupSession(status="failed", triggered_by="cli", error_sample="rclone: 422")
        ok = BackupSession(status="completed", triggered_by="ui")
        db.session.add_all([failed, ok])
        db.session.commit()
        with patch("app.tonight.alerts.send_ntfy", return_value=True) as mock_ntfy:
            assert check_backup_failures(app) == 1
            assert check_backup_failures(app) == 0
        assert mock_ntfy.call_count == 1
        assert "422" in mock_ntfy.call_args[0][0]
