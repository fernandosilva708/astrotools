from datetime import UTC, datetime
from typing import Any, cast

from flask import Blueprint, jsonify, render_template, request
from flask_login import login_required
from skyfield.api import Topos, utc

from app.ephemeris.service import (
    earth,
    get_body_object,
    get_iss,
    loader,
    planets,
    ts,
    update_mpc_data,
)
from app.utils import LocationService

ephemeris_bp = Blueprint("ephemeris", __name__)


@ephemeris_bp.route("/")
@login_required
def index():
    """Apresenta a página principal de cálculo de efemérides."""
    loc = LocationService.get_current_location()
    return render_template("ephemeris/index.html", loc=loc)


@ephemeris_bp.route("/iss")
@login_required
def iss_page():
    """Apresenta a página de acompanhamento da Estação Espacial Internacional."""
    return render_template("ephemeris/iss.html")


@ephemeris_bp.route("/calculate", methods=["POST"])
@login_required
def calculate():
    """Calcula as coordenadas horizontais (altitude e azimute) e equatoriais de um alvo."""
    data = request.get_json() or {}
    target_name = data.get("target", "").lower().strip()

    loc = LocationService.get_current_location()
    lat = loc.latitude
    lon = loc.longitude
    elev = loc.elevation
    date_str = data.get("date", datetime.now(UTC).strftime("%Y-%m-%d"))

    body, body_type = get_body_object(target_name)
    if not body:
        return jsonify({"status": "error", "message": "Objeto não suportado."}), 404

    try:
        t = ts.utc(datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=utc))
        observer = earth + Topos(latitude_degrees=lat, longitude_degrees=lon, elevation_m=elev)

        if body_type == "satellite":
            difference = body - observer
            topocentric = difference.at(t)
            alt, az, distance = topocentric.altaz()
            ra, dec, _ = topocentric.radec()
        else:
            astrometric = observer.at(t).observe(body)
            alt, az, distance = astrometric.apparent().altaz()
            ra, dec, _ = astrometric.apparent().radec()

        return jsonify(
            {
                "status": "success",
                "target": target_name,
                "ra": f"{ra.hours:.4f}h",
                "dec": f"{dec.degrees:.4f}°",
                "alt": f"{alt.degrees:.4f}°",
                "az": f"{az.degrees:.4f}°",
                "distance": f"{distance.km:.2f} km"
                if body_type == "satellite"
                else f"{distance.au:.4f} AU",
            }
        )
    except ValueError:
        return jsonify(
            {"status": "error", "message": "Formato de data inválido. Use AAAA-MM-DD."}
        ), 400
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@ephemeris_bp.route("/calculate_iss", methods=["POST"])
@login_required
def calculate_iss():
    """Calcula a distância 3D instantânea da ISS em relação a um corpo celeste."""
    data = request.get_json() or {}
    target_name = data.get("target", "").lower().strip()

    target_map = {
        "sun": "sun",
        "moon": "moon",
        "mars": "mars",
        "jupiter": "jupiter barycenter",
        "saturn": "saturn barycenter",
    }

    iss = get_iss()
    if not iss or target_name not in target_map:
        return jsonify({"status": "error", "message": "ISS ou objeto não encontrado."}), 400

    try:
        t = ts.now()
        body = planets[target_map[target_name]]
        iss_pos = list(cast(Any, iss.at(t)).position.au)
        body_pos = list(cast(Any, body.at(t)).position.au)

        distance = sum((a - b) ** 2 for a, b in zip(iss_pos, body_pos, strict=False)) ** 0.5

        return jsonify({"status": "success", "distance_au": f"{distance:.4f}"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@ephemeris_bp.route("/update_ephemeris", methods=["POST"])
@login_required
def update_ephemeris():
    """Atualiza ficheiros de efemérides, TLEs e dados orbitais de cometas."""
    results = {"ephem": False, "tle": False, "mpc": False}
    try:
        try:
            loader.download("de440.bsp")
            if hasattr(loader, "download_delta_t"):
                loader.download_delta_t()
            if hasattr(loader, "download_iers"):
                loader.download_iers()
            results["ephem"] = True
        except Exception:
            pass

        try:
            loader.download(
                "https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle",
                filename="stations.txt",
            )
            results["tle"] = True
        except Exception:
            pass

        try:
            results["mpc"] = update_mpc_data()
        except Exception:
            pass

        return jsonify({"status": "success", "results": results})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500
