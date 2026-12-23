#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""CLI do alerta de céu limpo (R1-7).

Avalia o painel "Esta Noite" para a localização predefinida e, se o veredicto
for verde com nuvens médias abaixo do limiar, envia uma notificação via
ntfy.sh ou email (SMTP). Indicada para um timer systemd (ex: 18:00); o lock
atómico (``background_jobs``) impede execuções concorrentes e o dedup por dia
evita notificações repetidas.

Configuração (variáveis de ambiente no ``.env``):
  CLEAN_SKY_ALERT_ENABLED=1       activa o alerta (predefinição: desactivado)
  CLEAN_SKY_CLOUD_THRESHOLD=25    limiar de nuvens médias (%) para o alerta
  NTFY_TOPIC=<tópico>             canal ntfy.sh (tem prioridade sobre email)
  NTFY_BASE_URL=https://ntfy.sh   servidor ntfy (ou instância própria)
  SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASSWORD/SMTP_START_TLS
  ALERT_EMAIL_FROM/ALERT_EMAIL_TO  canal email (usado se não houver NTFY_TOPIC)

Sem canal configurado, o alerta é apenas registado no log da aplicação.
"""

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app  # noqa: E402


def main() -> int:
    app = create_app(os.environ.get("APP_ENV", "production"))
    with app.app_context():
        from app.tonight.alerts import load_alert_config, run_clean_sky_alert

        cfg = load_alert_config(app)
        result = run_clean_sky_alert(
            enabled=cfg["enabled"],
            cloud_threshold=cfg["cloud_threshold"],
            ntfy_topic=cfg["ntfy_topic"],
            ntfy_base_url=cfg["ntfy_base_url"],
            email_cfg=cfg["email_cfg"],
        )
        print(f"clean_sky_alert: [{result['status']}] {result['detail']}")
        return 0 if result["status"] in ("sent", "no_alert", "disabled", "skipped") else 1


if __name__ == "__main__":
    sys.exit(main())
