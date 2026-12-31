# SPDX-License-Identifier: GPL-2.0-only
"""Endpoint JSON de saúde do servidor para monitorização local e administradores."""

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user

from app.health.service import build_health_report

health_bp = Blueprint("health", __name__)

# O healthcheck corre no próprio host (127.0.0.1 / ::1); não é preciso sessão.
# Fora de loopback, só administradores autenticados podem consultar o relatório.
_LOOPBACK = frozenset({"127.0.0.1", "::1"})


@health_bp.get("/health.json")
def health_json():
    """Devolve o relatório de saúde (disco, BD, kernel, TLE, jobs e backup)."""
    if request.remote_addr not in _LOOPBACK and not (
        current_user.is_authenticated and current_user.is_admin
    ):
        abort(403)
    return jsonify(build_health_report())
