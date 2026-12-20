# SPDX-License-Identifier: GPL-2.0-only
"""Rotas e controladores do módulo de Plate Solving."""

import json
import os
from typing import cast

import requests
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from app.astrometry.services import (
    AstrometrySettingsService,
    ConnectivityService,
    get_astrometry_base_url,
)
from app.astrometry.solver import start_solving_thread
from app.models import GalleryImage, PlateSolveAttempt, User

astrometry_bp = Blueprint("astrometry", __name__)


def _current_user() -> User:
    """Devolve o utilizador autenticado real a partir do LocalProxy do Flask-Login."""
    return cast(User, current_user._get_current_object())


def solve_online(filepath: str, api_key: str) -> int | None:
    """Submete uma imagem à API pública do Astrometry.net (retrocompatibilidade)."""
    base_url = get_astrometry_base_url()
    login_url = f"{base_url}/login"
    payload = {"request-json": json.dumps({"apikey": api_key})}
    resp = requests.post(login_url, data=payload, timeout=20)
    if resp.status_code != 200:
        return None
    session = resp.json().get("session")
    if not session:
        return None

    upload_url = f"{base_url}/upload"
    with open(filepath, "rb") as f:
        files = {"file": f}
        data = {"request-json": json.dumps({"session": session})}
        upload_resp = requests.post(upload_url, files=files, data=data, timeout=60)

    if upload_resp.status_code != 200:
        return None

    return upload_resp.json().get("subid")


@astrometry_bp.route("/")
@login_required
def index():
    """Apresenta imagens pendentes/resolvidas e o histórico de auditoria de plate solve."""
    unsolved = GalleryImage.query.filter_by(user_id=current_user.id, plate_solved=False).all()
    solved = GalleryImage.query.filter_by(user_id=current_user.id, plate_solved=True).all()

    # Filtros para o histórico de tentativas
    page = request.args.get("page", 1, type=int)
    method_filter = request.args.get("method", "").strip()
    status_filter = request.args.get("status", "").strip()

    attempts_query = PlateSolveAttempt.query.filter(
        (PlateSolveAttempt.user_id == current_user.id)
        | (PlateSolveAttempt.image_id.in_([img.id for img in unsolved + solved]))
    )

    if method_filter:
        attempts_query = attempts_query.filter(PlateSolveAttempt.method == method_filter)
    if status_filter:
        attempts_query = attempts_query.filter(PlateSolveAttempt.status == status_filter)

    pagination = attempts_query.order_by(PlateSolveAttempt.started_at.desc()).paginate(
        page=page, per_page=10, error_out=False
    )
    attempts = pagination.items

    has_astrometry_key = AstrometrySettingsService.is_configured(
        user=_current_user(), app=current_app
    )

    return render_template(
        "astrometry/index.html",
        unsolved=unsolved,
        solved=solved,
        attempts=attempts,
        pagination=pagination,
        method_filter=method_filter,
        status_filter=status_filter,
        has_astrometry_key=has_astrometry_key,
    )


@astrometry_bp.route("/submit/<int:image_id>", methods=["POST"])
@login_required
def submit(image_id: int):
    """Submete uma imagem para plate solving (modo auto, offline ou online)."""
    image = GalleryImage.query.get_or_404(image_id)
    if image.user_id != current_user.id:
        abort(403)

    mode = request.args.get("mode", "auto")

    # Verifica se a imagem já se encontra em processo de resolução
    if image.astrometry_job_id:
        flash("Esta imagem já se encontra em processo de resolução.", "warning")
        return redirect(url_for("astrometry.index"))

    # Verifica se o ficheiro físico existe no disco
    if not os.path.exists(image.filepath):
        flash("Ficheiro de imagem não encontrado no sistema de ficheiros.", "danger")
        return redirect(url_for("astrometry.index"))

    # Validações prévias opcionais por modo
    if mode == "online":
        if not AstrometrySettingsService.is_configured(user=_current_user(), app=current_app):
            flash(
                "A chave da API da Astrometry.net não está configurada (verifique as Configurações).",
                "danger",
            )
            return redirect(url_for("astrometry.index"))

    success = start_solving_thread(current_app, image.id, mode=mode, user_id=current_user.id)
    if success:
        if mode == "auto":
            flash("Resolução iniciada: ASTAP com fallback automático para Astrometry.net.", "info")
        elif mode == "online":
            flash("Resolução remota via Astrometry.net iniciada em segundo plano.", "info")
        else:
            flash("Resolução local (ASTAP) iniciada em segundo plano.", "info")
    else:
        flash("Não foi possível iniciar o processo de resolução astrométrica.", "danger")

    return redirect(url_for("astrometry.index"))


@astrometry_bp.route("/test-key", methods=["POST"])
@login_required
def test_key():
    """Testa a validade da chave do Astrometry.net."""
    key = request.form.get("api_key") or AstrometrySettingsService.get_api_key(
        user=_current_user(), app=current_app
    )
    if not key:
        return jsonify({"success": False, "message": "Nenhuma chave de API fornecida."}), 400

    # Verifica conectividade primeiro
    if not ConnectivityService.check_internet():
        return jsonify(
            {
                "success": False,
                "message": "Sem ligação à Internet para validar a chave do Astrometry.net.",
            }
        ), 503

    valid, msg = AstrometrySettingsService.test_connection(key)
    return jsonify({"success": valid, "message": msg})
