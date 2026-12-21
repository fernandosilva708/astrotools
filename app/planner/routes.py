# SPDX-License-Identifier: GPL-2.0-only
from datetime import UTC, datetime, timedelta

from flask import Blueprint, jsonify, render_template
from flask_login import login_required
from skyfield.api import Star, wgs84

from app.ephemeris.service import EphemerisDataUnavailable, earth, ts
from app.models import CelestialObject
from app.timezone_utils import get_zoneinfo, to_local_time
from app.utils import LocationService

planner_bp = Blueprint("planner", __name__)

# Lista simplificada de objetos Messier e estrelas brilhantes para reserva
CATALOG = [
    {"name": "M31 Andromeda Galaxy", "ra": 0.712, "dec": 41.269},
    {"name": "M42 Orion Nebula", "ra": 5.588, "dec": -5.391},
    {"name": "M45 Pleiades", "ra": 3.790, "dec": 24.117},
    {"name": "M13 Hercules Cluster", "ra": 16.695, "dec": 36.460},
    {"name": "M51 Whirlpool Galaxy", "ra": 13.498, "dec": 47.195},
    {"name": "M81 Bode's Galaxy", "ra": 9.926, "dec": 69.065},
    {"name": "M27 Dumbbell Nebula", "ra": 19.993, "dec": 22.721},
    {"name": "M57 Ring Nebula", "ra": 18.885, "dec": 33.029},
    {"name": "M44 Beehive Cluster", "ra": 8.667, "dec": 19.667},
    {"name": "Polaris", "ra": 2.530, "dec": 89.264},
]


def _location_timezone(loc):
    """Obtém o fuso IANA da localização atual com recurso seguro a Lisboa."""
    return get_zoneinfo(getattr(loc, "timezone", None))


@planner_bp.route("/")
@login_required
def index():
    """Planeia a sessão de observação sugerindo objetos visíveis no céu local."""
    try:
        loc = LocationService.get_current_location()
        if loc is None:
            raise EphemerisDataUnavailable("Localização indisponível.")
        lat = loc.latitude
        lon = loc.longitude
        local_tz = _location_timezone(loc)
    except EphemerisDataUnavailable:
        lat, lon = 38.7223, -9.1393
        local_tz = get_zoneinfo(None)

    # Tenta carregar objetos celestes da base de dados
    catalog_objs = CelestialObject.query.all()
    if not catalog_objs:
        db_catalog = CATALOG
    else:
        db_catalog = [{"name": obj.name, "ra": obj.ra, "dec": obj.dec} for obj in catalog_objs]

    visible_objects = []
    try:
        observer = earth + wgs84.latlon(latitude_degrees=lat, longitude_degrees=lon)
        now = ts.now()

        for obj in db_catalog:
            star = Star(ra_hours=obj["ra"], dec_degrees=obj["dec"])
            alt, az, _ = observer.at(now).observe(star).apparent().altaz()

            visible_objects.append(
                {
                    "name": obj["name"],
                    "altitude": f"{alt.degrees:.1f}°",
                    "azimuth": f"{az.degrees:.1f}°",
                    "visible": alt.degrees > 10,
                    "alt_deg": alt.degrees,
                }
            )
    except EphemerisDataUnavailable:
        visible_objects = []

    visible_objects.sort(key=lambda x: x["alt_deg"], reverse=True)
    now_local = to_local_time(datetime.now(UTC), local_tz)
    return render_template(
        "planner/index.html",
        objects=visible_objects,
        now=now_local.strftime("%Y-%m-%d %H:%M") if now_local else "—",
    )


@planner_bp.route("/chart/<object_name>")
@login_required
def get_chart_data(object_name):
    """Gera pontos de altitude horária para as próximas 12 horas para um objeto."""
    try:
        loc = LocationService.get_current_location()
        if loc is None:
            raise EphemerisDataUnavailable("Localização indisponível.")
        lat = loc.latitude
        lon = loc.longitude
        local_tz = _location_timezone(loc)
    except EphemerisDataUnavailable:
        lat, lon = 38.7223, -9.1393
        local_tz = get_zoneinfo(None)

    # Procura primeiro na base de dados
    db_obj = CelestialObject.query.filter(CelestialObject.name.ilike(object_name)).first()
    if db_obj:
        ra_val = db_obj.ra
        dec_val = db_obj.dec
    else:
        # Fallback para o catálogo estático
        obj_data = next(
            (item for item in CATALOG if str(item.get("name", "")).lower() == object_name.lower()),
            None,
        )
        if not obj_data:
            return {"error": "Objeto não encontrado"}, 404
        ra_val = obj_data["ra"]
        dec_val = obj_data["dec"]

    star = Star(ra_hours=ra_val, dec_degrees=dec_val)
    labels, altitudes = [], []
    start_time = datetime.now(UTC)

    try:
        observer = earth + wgs84.latlon(latitude_degrees=lat, longitude_degrees=lon)
        for i in range(13):
            future_time = start_time + timedelta(hours=i)
            t = ts.utc(
                future_time.year,
                future_time.month,
                future_time.day,
                future_time.hour,
                future_time.minute,
            )
            alt, _, _ = observer.at(t).observe(star).apparent().altaz()

            local_future = to_local_time(future_time, local_tz)
            labels.append(local_future.strftime("%H:%M") if local_future else "—")
            altitudes.append(round(max(0, alt.degrees), 1))
    except EphemerisDataUnavailable as exc:
        return jsonify({"error": str(exc)}), 503

    return {"labels": labels, "altitudes": altitudes, "object": object_name}
