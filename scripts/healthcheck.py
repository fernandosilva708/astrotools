#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""CLI do monitor de saúde mínima (R3-3).

Verifica o estado do serviço AstroTools na Raspberry Pi e notifica em caso de
falha, cumprindo o critério "falha do serviço é detetada em <5 min" quando
agendado pelo timer systemd ``astrotools-healthcheck.timer`` (2 em 2 minutos).

Verificações efetuadas:
  1. Estado systemd do serviço ``astrotools.service`` (``systemctl is-active``).
  2. Resposta HTTP do endpoint público ``/auth/login`` (200 esperado).

Notificação (opcional, reutiliza os canais do alerta de céu limpo R1-7):
  - ntfy.sh se ``NTFY_TOPIC`` estiver definido (tem prioridade);
  - email SMTP se ``ALERT_EMAIL_TO``/``SMTP_HOST`` estiverem definidos;
  - sem canal configurado, apenas log/journalctl.

Anti-spam: a notificação de falha é deduplicada durante 1 hora
(``ExternalCacheService``); a recuperação é notificada uma única vez.

Código de saída: 0 se saudável, 1 se com falha (visível em ``systemctl status``
do timer e no journal).
"""

import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app  # noqa: E402

SERVICE_NAME = os.environ.get("HEALTHCHECK_SERVICE", "astrotools.service")
STATE_KEY = "healthcheck_state"
FAIL_ALERT_KEY = "healthcheck_fail_alert"
# TTL da deduplicação da notificação de falha (segundos): 1 hora.
FAIL_ALERT_TTL = 3600
# TTL do estado persistido (24 h): cobre falhas prolongadas para a
# notificação de recuperação ser enviada mesmo após vários ciclos.
STATE_TTL = 86400


def check_systemd_service() -> tuple[bool, str]:
    """Confirma que o serviço systemd está ativo; devolve (ok, detalhe)."""
    try:
        result = subprocess.run(
            ["systemctl", "is-active", SERVICE_NAME],
            capture_output=True,
            text=True,
            timeout=10,
        )
        active = result.stdout.strip() == "active"
        return active, f"systemctl is-active {SERVICE_NAME}: {result.stdout.strip() or '?'}"
    except (FileNotFoundError, subprocess.SubprocessError) as exc:
        # systemctl indisponível (ex: desenvolvimento local): ignorar este check.
        return True, f"systemctl indisponível ({type(exc).__name__}); check ignorado."


def check_http() -> tuple[bool, str]:
    """Confirma que a aplicação responde e que o relatório /health.json não está vermelho.

    Recua para /auth/login se o endpoint /health.json não existir (versões
    anteriores da aplicação), mantendo compatibilidade durante o deploy.
    """
    import requests

    port = os.environ.get("PORT", "5000")
    health_url = f"http://127.0.0.1:{port}/health.json"
    try:
        resp = requests.get(health_url, timeout=10)
        if resp.status_code == 200:
            try:
                payload = resp.json()
            except (AttributeError, ValueError):
                payload = None
            if isinstance(payload, dict):
                verdict = payload.get("verdict") or {}
                level = verdict.get("level")
                if level == "red":
                    reasons = ", ".join(
                        r.get("text", "") if isinstance(r, dict) else str(r)
                        for r in (verdict.get("reasons") or [])[:3]
                    )
                    return (
                        False,
                        f"GET {health_url} → saúde vermelha: {reasons or 'ver /health.json'}",
                    )
                return True, f"GET {health_url} → 200 ({level or 'ok'})"
        elif resp.status_code != 404:
            return False, f"GET {health_url} → {resp.status_code}"
    except requests.RequestException as exc:
        return False, f"GET {health_url} falhou ({type(exc).__name__}: {exc})"

    url = f"http://127.0.0.1:{port}/auth/login"
    try:
        resp = requests.get(url, timeout=10)
        ok = resp.status_code == 200
        return ok, f"GET {url} → {resp.status_code}"
    except requests.RequestException as exc:
        return False, f"GET {url} falhou ({type(exc).__name__}: {exc})"


def notify(app, message: str, title: str) -> None:
    """Envia a notificação pelo canal configurado (ntfy ou email), se existir."""
    from app.tonight.alerts import load_alert_config, send_email, send_ntfy

    cfg = load_alert_config(app)
    if cfg["ntfy_topic"]:
        send_ntfy(message, cfg["ntfy_topic"], cfg["ntfy_base_url"], title)
    elif cfg["email_cfg"]:
        send_email(message, cfg["email_cfg"])
    else:
        print(f"{title}: {message}")


def main() -> int:
    app = create_app(os.environ.get("APP_ENV", "production"))
    with app.app_context():
        from app.jobs import ExternalCacheService

        systemd_ok, systemd_detail = check_systemd_service()
        http_ok, http_detail = check_http()
        healthy = systemd_ok and http_ok

        # Alertas de falha de backup (galeria/BD), deduplicados por sessão.
        try:
            from app.tonight.alerts import check_backup_failures

            check_backup_failures(app)
        except Exception:
            print("healthcheck: AVISO: não foi possível verificar falhas de backup.")

        previous = ExternalCacheService.get(STATE_KEY)
        was_down = isinstance(previous, dict) and previous.get("state") == "down"

        if healthy:
            if was_down:
                notify(
                    app,
                    "AstroTools recuperou: o serviço voltou a responder normalmente.\n"
                    f"• {systemd_detail}\n• {http_detail}",
                    "AstroTools: serviço recuperado",
                )
            ExternalCacheService.set(STATE_KEY, {"state": "up"}, ttl_seconds=STATE_TTL)
            print(f"healthcheck: OK | {systemd_detail} | {http_detail}")
            return 0

        # Com falha: notifica uma vez por hora (dedup) e no journal sempre.
        message = (
            "AstroTools com falha! Verifique o serviço na Raspberry Pi.\n"
            f"• {systemd_detail}\n• {http_detail}"
        )
        if ExternalCacheService.get(FAIL_ALERT_KEY) is None:
            notify(app, message, "AstroTools: FALHA do serviço")
            ExternalCacheService.set(FAIL_ALERT_KEY, {"failed": True}, ttl_seconds=FAIL_ALERT_TTL)
        ExternalCacheService.set(STATE_KEY, {"state": "down"}, ttl_seconds=STATE_TTL)
        print(f"healthcheck: FALHA | {systemd_detail} | {http_detail}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
