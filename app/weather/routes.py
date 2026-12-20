# SPDX-License-Identifier: GPL-2.0-only
from datetime import UTC, datetime

from flask import Blueprint, jsonify, render_template, request
from flask_login import current_user, login_required

from app import db
from app.models import AppConfig, Location
from app.timezone_utils import get_zoneinfo, to_local_time
from app.utils import LocationService, safe_get

weather_bp = Blueprint("weather", __name__)


@weather_bp.route("/")
@login_required
def index():
    """Apresenta a interface de previsão meteorológica astronómica."""
    locations = Location.query.filter_by(user_id=current_user.id).all()
    return render_template("weather/index.html", locations=locations)


@weather_bp.route("/api_data")
@login_required
def api_data():
    """Obtém previsões meteorológicas horárias especializadas a partir da API Open-Meteo."""
    location_id = request.args.get("location_id")
    location = None
    if location_id and location_id != "default":
        location = Location.query.filter_by(id=location_id, user_id=current_user.id).first()

    if not location:
        location = LocationService.get_current_location()

    lat = location.latitude
    lon = location.longitude
    local_tz = get_zoneinfo(getattr(location, "timezone", None))

    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat,
        "longitude": lon,
        "hourly": "temperature_2m,relative_humidity_2m,cloud_cover,visibility,wind_speed_10m,pressure_msl,dew_point_2m",
        # A API devolve as horas em UTC; a conversão é feita para o fuso IANA local.
        "timezone": "UTC",
        "forecast_days": 2,
    }

    try:
        resp = safe_get(url, params=params)
        data = resp.json()

        # Guarda a data e hora do último pedido bem-sucedido em UTC
        last_update_utc = datetime.now(UTC)
        last_update = last_update_utc.isoformat()
        config = AppConfig.query.filter_by(key="WEATHER_LAST_UPDATE").first()
        if not config:
            config = AppConfig(key="WEATHER_LAST_UPDATE", value=last_update)
            db.session.add(config)
        else:
            config.value = last_update
        db.session.commit()

        hourly = data.get("hourly", {})
        times = hourly.get("time", [])
        temps = hourly.get("temperature_2m", [])
        humidity = hourly.get("relative_humidity_2m", [])
        pressure = hourly.get("pressure_msl", [])
        dew_point = hourly.get("dew_point_2m", [])
        wind_speed = hourly.get("wind_speed_10m", [])
        clouds = hourly.get("cloud_cover", [])

        forecast = []
        now_utc = datetime.now(UTC)

        def estimate_seeing(c_cover, w_spd):
            """Estima a qualidade de seeing astronómico com base em nuvens e vento."""
            if c_cover < 10 and w_spd < 10:
                return "Bom"
            if c_cover < 30 and w_spd < 20:
                return "Médio"
            return "Pobre"

        def estimate_transparency(c_cover):
            """Estima a transparência do céu em função da cobertura de nuvens."""
            if c_cover < 10:
                return "Excelente"
            if c_cover < 30:
                return "Boa"
            return "Pobre"

        for i in range(len(times)):
            try:
                f_time_utc = datetime.fromisoformat(str(times[i]))
            except ValueError:
                continue
            if f_time_utc.tzinfo is None:
                f_time_utc = f_time_utc.replace(tzinfo=UTC)
            else:
                f_time_utc = f_time_utc.astimezone(UTC)
            if f_time_utc >= now_utc and len(forecast) < 24:
                f_time_local = to_local_time(f_time_utc, local_tz)
                forecast.append(
                    {
                        "time": f_time_local.strftime("%H:%M") if f_time_local else "—",
                        "time_utc": f_time_utc.isoformat(),
                        "temps": temps[i],
                        "temp": f"{temps[i]}°C",
                        "humidity": f"{humidity[i]}%",
                        "pressure": f"{pressure[i]} hPa",
                        "dew_point": f"{dew_point[i]}°C",
                        "wind": f"{wind_speed[i]} km/h",
                        "clouds": clouds[i],
                        "seeing": estimate_seeing(clouds[i], wind_speed[i]),
                        "transparency": estimate_transparency(clouds[i]),
                        "status": "Céu Limpo" if clouds[i] < 20 else "Nublado",
                    }
                )

        last_update_local = to_local_time(last_update_utc, local_tz)
        return jsonify(
            {
                "forecast": forecast,
                "last_update": last_update,
                "last_update_local": last_update_local.strftime("%Y-%m-%d %H:%M:%S")
                if last_update_local
                else None,
                "timezone": getattr(local_tz, "key", str(local_tz)),
                "source": "Open-Meteo",
            }
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 500
