# SPDX-License-Identifier: GPL-2.0-only
from flask import Blueprint, render_template
from flask_login import current_user, login_required
from skyfield.api import Star, wgs84

from app.backup.routes import get_backup_status
from app.ephemeris.service import EphemerisDataUnavailable, earth, ts
from app.models import GalleryImage, Observation
from app.planner.routes import CATALOG
from app.utils import LocationService

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
@login_required
def index():
    """Apresenta o painel principal com resumo do diário, galeria, backup e objetos visíveis."""
    # Estatísticas e dados globais do utilizador autenticado
    image_count = GalleryImage.query.filter_by(user_id=current_user.id).count()
    images_no_backup = GalleryImage.query.filter_by(
        user_id=current_user.id, backup_status=False
    ).all()
    obs_count = Observation.query.filter_by(user_id=current_user.id).count()

    # Itens recentes para acesso rápido
    recent_images = (
        GalleryImage.query.filter_by(user_id=current_user.id)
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

    # Determinação dos objetos visíveis em tempo real com base na localização do utilizador
    visible_now = []
    try:
        loc = LocationService.get_current_location()
        if loc is None:
            raise EphemerisDataUnavailable("Localização indisponível.")
        observer = earth + wgs84.latlon(
            latitude_degrees=loc.latitude, longitude_degrees=loc.longitude
        )
        now_ts = ts.now()

        for obj in CATALOG[:5]:  # Otimização: processar apenas os primeiros 5 alvos no dashboard
            star = Star(ra_hours=obj["ra"], dec_degrees=obj["dec"])
            alt, _, _ = observer.at(now_ts).observe(star).apparent().altaz()
            if alt.degrees > 10:
                visible_now.append({"name": obj["name"], "alt": f"{alt.degrees:.1f}°"})
    except EphemerisDataUnavailable:
        visible_now = []

    return render_template(
        "dashboard/index.html",
        image_count=image_count,
        images_no_backup=images_no_backup,
        obs_count=obs_count,
        recent_images=recent_images,
        recent_observations=recent_observations,
        visible_now=visible_now,
        backup_status=get_backup_status(),
    )
