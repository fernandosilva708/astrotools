# SPDX-License-Identifier: GPL-2.0-only
"""Endpoints públicos de sondagem de vida e prontidão (healthchecks).

Ao contrário do cartão de saúde do dashboard (``app/health/service.py``,
restrito a administradores e com agregação pesada de disco/jobs/backups),
estes endpoints são leves e não exigem sessão:

* ``GET /healthz`` — *liveness*: o processo web está a responder. Não toca
  na base de dados nem em serviços externos, para nunca falhar por latência
  de I/O; é o alvo do timer ``scripts/healthcheck.py`` e de sondas externas.
* ``GET /readyz`` — *readiness*: a dependência mínima (base de dados SQLite)
  está acessível. Responde 503 quando a BD não responde a ``SELECT 1``.
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify
from sqlalchemy import text

from app import db

logger = logging.getLogger(__name__)

health_bp = Blueprint("health", __name__)


@health_bp.get("/healthz")
def healthz():
    """Sonda de vida mínima (sem autenticação, sem I/O)."""
    return jsonify(status="ok"), 200


@health_bp.get("/readyz")
def readyz():
    """Sonda de prontidão: verifica acesso à base de dados."""
    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        # Base bloqueada/indisponível: a sonda falha sem propagar 500.
        db.session.rollback()
        logger.warning("readyz: verificação da base de dados falhou.", exc_info=True)
        return jsonify(status="not_ready", checks={"database": "error"}), 503
    return jsonify(status="ready", checks={"database": "ok"}), 200
