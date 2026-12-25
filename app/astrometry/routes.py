# SPDX-License-Identifier: GPL-2.0-only
"""Rotas e controladores do módulo de Plate Solving."""

import os
from typing import cast

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import select

from app.astrometry.services import (
    AstrometrySettingsService,
    ConnectivityService,
)
from app.astrometry.solver import start_solving_thread
from app.models import GalleryImage, PlateSolveAttempt, User
from app.utils import flash_i18n

astrometry_bp = Blueprint("astrometry", __name__)


def _current_user() -> User:
    """Devolve o utilizador autenticado real a partir do LocalProxy do Flask-Login."""
    return cast(User, current_user._get_current_object())


@astrometry_bp.route("/")
@login_required
def index():
    """Apresenta imagens pendentes/resolvidas e o histórico paginado de auditoria."""
    unsolved_page = request.args.get("unsolved_page", 1, type=int)
    solved_page = request.args.get("solved_page", 1, type=int)
    page = request.args.get("page", 1, type=int)
    method_filter = request.args.get("method", "").strip()
    status_filter = request.args.get("status", "").strip()

    unsolved_pagination = (
        GalleryImage.query.filter_by(user_id=current_user.id, plate_solved=False)
        .order_by(GalleryImage.created_at.desc())
        .paginate(page=unsolved_page, per_page=10, error_out=False)
    )
    solved_pagination = (
        GalleryImage.query.filter_by(user_id=current_user.id, plate_solved=True)
        .order_by(GalleryImage.created_at.desc())
        .paginate(page=solved_page, per_page=10, error_out=False)
    )

    user_image_ids = select(GalleryImage.id).where(GalleryImage.user_id == current_user.id)
    attempts_query = PlateSolveAttempt.query.filter(
        (PlateSolveAttempt.user_id == current_user.id)
        | (PlateSolveAttempt.image_id.in_(user_image_ids))
    )

    if method_filter:
        attempts_query = attempts_query.filter(PlateSolveAttempt.method == method_filter)
    if status_filter:
        attempts_query = attempts_query.filter(PlateSolveAttempt.status == status_filter)

    pagination = attempts_query.order_by(PlateSolveAttempt.started_at.desc()).paginate(
        page=page, per_page=10, error_out=False
    )

    has_astrometry_key = AstrometrySettingsService.is_configured(
        user=_current_user(), app=current_app
    )

    return render_template(
        "astrometry/index.html",
        unsolved=unsolved_pagination.items,
        solved=solved_pagination.items,
        unsolved_pagination=unsolved_pagination,
        solved_pagination=solved_pagination,
        attempts=pagination.items,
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
    if mode not in {"auto", "offline", "online"}:
        mode = "auto"

    if image.astrometry_job_id:
        flash_i18n(
            "astrometry_job_in_progress",
            "Esta imagem já se encontra em processo de resolução.",
            "warning",
        )
        return redirect(url_for("astrometry.index"))

    if not os.path.exists(image.filepath):
        flash_i18n(
            "astrometry_file_missing",
            "Ficheiro de imagem não encontrado no sistema de ficheiros.",
            "danger",
        )
        return redirect(url_for("astrometry.index"))

    if mode == "online" and not AstrometrySettingsService.is_configured(
        user=_current_user(), app=current_app
    ):
        flash_i18n(
            "astrometry_api_not_configured",
            "A chave da API da Astrometry.net não está configurada (verifique as Configurações).",
            "danger",
        )
        return redirect(url_for("astrometry.index"))

    success = start_solving_thread(current_app, image.id, mode=mode, user_id=current_user.id)
    if success:
        if mode == "auto":
            flash_i18n(
                "astrometry_started_auto",
                "Resolução iniciada: ASTAP com fallback automático para Astrometry.net.",
                "info",
            )
        elif mode == "online":
            flash_i18n(
                "astrometry_started_online",
                "Resolução remota via Astrometry.net iniciada em segundo plano.",
                "info",
            )
        else:
            flash_i18n(
                "astrometry_started_offline",
                "Resolução local (ASTAP) iniciada em segundo plano.",
                "info",
            )
    else:
        flash_i18n(
            "astrometry_already_solving",
            "Esta imagem já tem uma resolução em curso ou o ficheiro está inacessível.",
            "warning",
        )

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

    if not ConnectivityService.check_internet():
        return jsonify(
            {
                "success": False,
                "message": "Sem ligação à Internet para validar a chave do Astrometry.net.",
            }
        ), 503

    valid, msg = AstrometrySettingsService.test_connection(key)
    return jsonify({"success": valid, "message": msg})
