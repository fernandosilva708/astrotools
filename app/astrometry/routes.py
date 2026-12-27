# SPDX-License-Identifier: GPL-2.0-only
"""Rotas e controladores do módulo de Plate Solving."""

import os
from typing import cast

from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import select

from app import db
from app.astrometry.services import AstrometrySettingsService
from app.astrometry.solver import schedule_auto_solve, start_solving_thread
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


@astrometry_bp.route("/resolve-pending", methods=["POST"])
@login_required
def resolve_pending():
    """Enfileira plate solving automático para todas as imagens pendentes do utilizador.

    Espelho na UI da CLI ``scripts/auto-solve-pending.py``: usa o mesmo pool
    de concorrência limitada (``AUTO_SOLVE_MAX_WORKERS``) e o mesmo lock
    atómico, pelo que imagens já em resolução ou sem ficheiro são
    silenciosamente ignoradas. Indicada para recuperar backlog após
    reinícios ou importações grandes do Seestar sem ter de submeter
    imagem a imagem.
    """
    pending_ids = [
        row[0]
        for row in db.session.query(GalleryImage.id)
        .filter(GalleryImage.user_id == current_user.id, GalleryImage.plate_solved.is_(False))
        .order_by(GalleryImage.id)
        .all()
    ]
    if not pending_ids:
        flash_i18n(
            "astrometry_resolve_pending_none",
            "Não há imagens pendentes de resolução.",
            "info",
        )
        return redirect(url_for("astrometry.index"))

    queued = schedule_auto_solve(current_app, pending_ids)
    if queued:
        flash_i18n(
            "astrometry_resolve_pending_queued",
            "Resolução enfileirada para {queued} de {total} imagem(ns) pendentes (o resto já está em resolução).",
            "success",
            queued=queued,
            total=len(pending_ids),
        )
    else:
        flash_i18n(
            "astrometry_resolve_pending_busy",
            "Nenhuma imagem foi enfileirada: todas as pendentes já estão em resolução.",
            "warning",
        )
    return redirect(url_for("astrometry.index"))
