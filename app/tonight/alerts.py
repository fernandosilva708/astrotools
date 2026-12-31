# SPDX-License-Identifier: GPL-2.0-only
"""Alertas de céu limpo (R1-7): avaliação do painel "Esta Noite" e notificação.

A lógica é deliberadamente independente do request HTTP para poder ser executada
por um timer systemd (`scripts/clean-sky-alert.py`) ou por testes.
"""

from __future__ import annotations

import logging
import smtplib
from datetime import date
from email.message import EmailMessage

import requests

from app.jobs import BackgroundJobService, ExternalCacheService

logger = logging.getLogger(__name__)

# Chave do lock atómico partilhado pela UI/CLI (evita execuções concorrentes).
JOB_LOCK_KEY = "clean_sky_alert"


def evaluate_tonight(tonight: dict | None, cloud_threshold: int) -> bool:
    """Devolve True quando o veredicto é verde e as nuvens médias estão abaixo do limiar."""
    tonight = tonight or {}
    verdict = tonight.get("verdict") or {}
    if verdict.get("level") != "green":
        return False
    weather = tonight.get("weather") or {}
    avg_clouds = weather.get("avg_clouds")
    if avg_clouds is None:
        return False
    return avg_clouds < cloud_threshold


def build_alert_message(tonight: dict) -> str:
    """Monta a mensagem de notificação a partir do agregado 'Esta Noite'."""
    location = (tonight or {}).get("location") or {}
    dark = (tonight or {}).get("dark") or {}
    moon = (tonight or {}).get("moon") or {}
    weather = (tonight or {}).get("weather") or {}
    name = location.get("name") or "a localização predefinida"
    lines = [
        "AstroTools: noite propícia para observar!",
        f"Local: {name}",
        f"Janela escura: {dark.get('start', '—')} – {dark.get('end', '—')} "
        f"({dark.get('hours', 0)} h)",
        f"Nuvens médias: {weather.get('avg_clouds', '—')}%",
    ]
    illumination = moon.get("illumination")
    if illumination is not None:
        lines.append(f"Iluminação lunar: {illumination}%")
    reasons = (tonight.get("verdict") or {}).get("reasons") or []
    for reason in reasons[:3]:
        # Razão pode ser dict i18n ({text, key, vars}) ou string de cache
        # antigo; a mensagem ntfy usa sempre o texto visível.
        text = reason.get("text", "") if isinstance(reason, dict) else reason
        lines.append(f"• {text}")
    return "\n".join(lines)


def send_ntfy(message: str, topic: str, base_url: str, title: str) -> bool:
    """Publica a mensagem num tópico ntfy.sh; devolve True em caso de sucesso."""
    url = f"{base_url.rstrip('/')}/{topic}"
    try:
        resp = requests.post(
            url, data=message.encode("utf-8"), headers={"Title": title}, timeout=15
        )
        resp.raise_for_status()
        return True
    except Exception:
        logger.exception("Falha ao enviar notificação ntfy para %s", topic)
        return False


def send_email(message: str, cfg: dict) -> bool:
    """Envia a mensagem por SMTP (STARTTLS quando disponível); devolve True em caso de sucesso."""
    to_addr = cfg.get("to")
    from_addr = cfg.get("from") or cfg.get("user")
    host = cfg.get("smtp_host")
    if not (to_addr and from_addr and host):
        return False
    try:
        msg = EmailMessage()
        msg["Subject"] = cfg.get("subject", "AstroTools: céu limpo esta noite")
        msg["From"] = from_addr
        msg["To"] = to_addr
        msg.set_content(message)
        with smtplib.SMTP(host, int(cfg.get("smtp_port") or 587), timeout=20) as server:
            server.ehlo()
            if cfg.get("start_tls", True):
                try:
                    server.starttls()
                    server.ehlo()
                except smtplib.SMTPNotSupportedError:
                    pass
            if cfg.get("user"):
                server.login(cfg["user"], cfg.get("password") or "")
            server.send_message(msg)
        return True
    except Exception:
        logger.exception("Falha ao enviar alerta por email para %s", to_addr)
        return False


def _dedup_key(today: date) -> str:
    return f"clean_sky_alert_sent:{today.isoformat()}"


def run_clean_sky_alert(
    *,
    enabled: bool,
    cloud_threshold: int = 25,
    ntfy_topic: str | None = None,
    ntfy_base_url: str = "https://ntfy.sh",
    email_cfg: dict | None = None,
    today: date | None = None,
) -> dict:
    """Orquestra o alerta: lock atómico, dedup por dia, avaliação e notificação.

    Devolve um resumo ``{"status": ..., "detail": ...}`` para registo no job e CLI.
    """
    today = today or date.today()

    job = BackgroundJobService.acquire(
        job_type="clean_sky_alert",
        resource_key=JOB_LOCK_KEY,
        initial_result="Alerta céu limpo em curso...",
        stale_after_seconds=900,
    )
    if job is None:
        return {"status": "skipped", "detail": "Outra execução já está em curso (lock activo)."}

    try:
        if not enabled:
            BackgroundJobService.finish(
                JOB_LOCK_KEY, status="completed", last_result="Desactivado por configuração."
            )
            return {"status": "disabled", "detail": "CLEAN_SKY_ALERT_ENABLED não está activo."}

        if ExternalCacheService.get(_dedup_key(today)) is not None:
            BackgroundJobService.finish(
                JOB_LOCK_KEY, status="completed", last_result="Alerta já enviado hoje (dedup)."
            )
            return {"status": "skipped", "detail": "Alerta já enviado hoje."}

        # Importação local para permitir mock nos testes e evitar ciclos.
        from app.timezone_utils import get_zoneinfo
        from app.tonight.service import build_tonight
        from app.utils import LocationService

        loc = LocationService.get_current_location()
        tonight = build_tonight(
            loc.latitude,
            loc.longitude,
            loc.name,
            elev_m=float(getattr(loc, "elevation", 0) or 0),
            local_tz=get_zoneinfo(getattr(loc, "timezone", None)),
        )

        if not evaluate_tonight(tonight, cloud_threshold):
            verdict = (tonight.get("verdict") or {}).get("level", "?")
            BackgroundJobService.finish(
                JOB_LOCK_KEY,
                status="completed",
                last_result=f"Sem alerta (veredicto: {verdict}).",
            )
            return {"status": "no_alert", "detail": f"Veredicto '{verdict}' não justifica alerta."}

        message = build_alert_message(tonight)
        sent = False
        channel = "nenhum"
        if ntfy_topic:
            sent = send_ntfy(message, ntfy_topic, ntfy_base_url, "AstroTools: céu limpo")
            channel = "ntfy"
        elif email_cfg:
            sent = send_email(message, email_cfg)
            channel = "email"
        else:
            logger.info("Alerta de céu limpo (sem canal configurado):\n%s", message)

        if sent:
            ExternalCacheService.set(_dedup_key(today), {"sent_at": str(today)}, ttl_seconds=86400)

        result = f"Notificação enviada via {channel}." if sent else "Alerta avaliado; envio falhou."
        BackgroundJobService.finish(
            JOB_LOCK_KEY,
            status="completed" if sent else "failed",
            last_result=result,
        )
        return {"status": "sent" if sent else "send_failed", "detail": result}
    except Exception as exc:
        logger.exception("Erro no alerta de céu limpo.")
        BackgroundJobService.finish(
            JOB_LOCK_KEY, status="failed", last_result=f"Erro: {type(exc).__name__}"
        )
        return {"status": "error", "detail": str(exc)}


def check_backup_failures(app) -> int:
    """Notifica falhas recentes de backup (galeria ou base) uma única vez.

    Chamado pelo healthcheck (timer de 2 em 2 min) quando existe canal ntfy ou
    SMTP configurado. A deduplicação usa ``ExternalCache`` por ID de sessão
    durante 24 h, para não repetir a mesma falha a cada ciclo.
    """
    from datetime import UTC, datetime, timedelta

    from app.jobs import ExternalCacheService
    from app.models import BackupSession

    cfg = load_alert_config(app)
    if not (cfg["ntfy_topic"] or cfg["email_cfg"]):
        return 0

    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=24)
    failed = (
        BackupSession.query.filter(
            BackupSession.status.in_(("failed", "timeout")),
            BackupSession.started_at >= cutoff,
        )
        .order_by(BackupSession.started_at.desc())
        .limit(10)
        .all()
    )
    sent = 0
    for session in failed:
        dedup_key = f"backup_failure_notified:{session.id}"
        try:
            if ExternalCacheService.get(dedup_key) is not None:
                continue
        except Exception:
            logger.debug("Falha ao consultar dedup de alerta de backup.", exc_info=True)
        sample = (session.error_sample or "sem detalhe")[:300]
        message = "\n".join(
            [
                "AstroTools: falha no backup!",
                f"Origem: {session.triggered_by} | Estado: {session.status}",
                f"Início: {session.started_at:%d/%m/%Y %H:%M} UTC",
                f"Detalhe: {sample}",
            ]
        )
        if cfg["ntfy_topic"]:
            ok = send_ntfy(
                message, cfg["ntfy_topic"], cfg["ntfy_base_url"], "AstroTools: backup falhou"
            )
        else:
            ok = send_email(message, cfg["email_cfg"])
        if ok:
            try:
                ExternalCacheService.set(dedup_key, {"session_id": session.id}, ttl_seconds=86400)
            except Exception:
                logger.debug("Falha ao guardar dedup de alerta de backup.", exc_info=True)
            sent += 1
    return sent


def load_alert_config(app) -> dict:
    """Lê a configuração do alerta das variáveis de ambiente da aplicação."""
    email_cfg = None
    if app.config.get("ALERT_EMAIL_TO") and app.config.get("SMTP_HOST"):
        email_cfg = {
            "to": app.config.get("ALERT_EMAIL_TO"),
            "from": app.config.get("ALERT_EMAIL_FROM"),
            "smtp_host": app.config.get("SMTP_HOST"),
            "smtp_port": app.config.get("SMTP_PORT"),
            "user": app.config.get("SMTP_USER"),
            "password": app.config.get("SMTP_PASSWORD"),
            "start_tls": str(app.config.get("SMTP_START_TLS", "1")) != "0",
        }
    return {
        "enabled": str(app.config.get("CLEAN_SKY_ALERT_ENABLED", "0")) == "1",
        "cloud_threshold": int(app.config.get("CLEAN_SKY_CLOUD_THRESHOLD", 25)),
        "ntfy_topic": app.config.get("NTFY_TOPIC") or None,
        "ntfy_base_url": app.config.get("NTFY_BASE_URL", "https://ntfy.sh"),
        "email_cfg": email_cfg,
    }
