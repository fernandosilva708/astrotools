# SPDX-License-Identifier: GPL-2.0-only
import logging

from flask import Blueprint, render_template
from flask_login import current_user, login_required

from app import db
from app.backup.routes import get_backup_status
from app.ephemeris.service import EphemerisDataUnavailable
from app.models import GalleryImage, Observation
from app.timezone_utils import get_zoneinfo
from app.utils import LocationService, i18n_reason

logger = logging.getLogger(__name__)

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
@login_required
def index():
    """Apresenta o painel principal com o agregado "Esta Noite" e resumos do utilizador."""
    # Estatísticas e dados globais do utilizador autenticado
    image_count = GalleryImage.query.filter_by(user_id=current_user.id).count()
    images_no_backup = GalleryImage.query.filter_by(
        user_id=current_user.id, backup_status=False
    ).count()
    obs_count = Observation.query.filter_by(user_id=current_user.id).count()

    # Itens recentes para acesso rápido. As miniaturas só precisam de
    # id/título/ficheiro: consultar apenas essas colunas evita carregar
    # ``description`` (potencialmente longa) em cada visita ao painel.
    recent_images = (
        db.session.query(GalleryImage.id, GalleryImage.title, GalleryImage.filename)
        .filter(GalleryImage.user_id == current_user.id)
        .order_by(GalleryImage.created_at.desc())
        .limit(4)
        .all()
    )
    recent_observations = (
        Observation.query.filter_by(user_id=current_user.id)
        .order_by(Observation.observed_at.desc())
        .limit(4)
        .all()
    )

    # Painel "Esta Noite": efemérides + meteorologia + ISS para a localização atual.
    loc = LocationService.get_current_location()
    tonight = None
    tonight_error = None
    try:
        from app.tonight.service import build_tonight

        tonight = build_tonight(
            loc.latitude,
            loc.longitude,
            loc.name,
            elev_m=float(getattr(loc, "elevation", 0) or 0),
            local_tz=get_zoneinfo(getattr(loc, "timezone", None)),
        )
    except EphemerisDataUnavailable:
        tonight_error = i18n_reason(
            "Os dados de efemérides (kernel DE440) ainda não estão disponíveis. "
            "Volte mais tarde ou contacte o administrador.",
            "tonight_error_no_kernel",
        )
    except Exception:
        logger.exception("Falha ao construir o painel 'Esta Noite' no dashboard.")
        tonight_error = i18n_reason(
            "Não foi possível calcular o painel 'Esta Noite'.",
            "tonight_error_generic",
        )

    # Cartão de saúde do servidor: visível apenas para administradores.
    health = None
    if current_user.is_admin:
        try:
            from app.health.service import build_health_report

            health = build_health_report()
        except Exception:
            logger.exception("Falha ao construir o relatório de saúde no dashboard.")

    return render_template(
        "dashboard/index.html",
        image_count=image_count,
        images_no_backup=images_no_backup,
        obs_count=obs_count,
        recent_images=recent_images,
        recent_observations=recent_observations,
        backup_status=get_backup_status(),
        tonight=tonight,
        tonight_error=tonight_error,
        location_name=loc.name,
        health=health,
    )
