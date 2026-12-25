# SPDX-License-Identifier: GPL-2.0-only
import logging
from datetime import UTC, datetime

from flask import Blueprint, current_app, jsonify, render_template, request
from flask_login import current_user, login_required

from app import db
from app.jobs import ExternalCacheService
from app.models import Location, SystemSetting
from app.timezone_utils import get_zoneinfo, to_local_time
from app.utils import LocationService, safe_get
from app.weather.quality import (
    SEEING_KEYS,
    SKY_KEYS,
    TRANSPARENCY_KEYS,
    average_upper_wind,
    estimate_seeing,
    estimate_transparency,
    sky_status,
)

logger = logging.getLogger(__name__)

weather_bp = Blueprint("weather", __name__)

WEATHER_CACHE_TTL_SECONDS = 900


def _safe_get(values, index: int, default=None):
    """Lê ``values[index]`` com tolerância a listas mais curtas (cache antigo)."""
    if index < len(values):
        return values[index]
    return default


def _build_weather_forecast(
    data: dict, *, local_tz, last_update_utc: datetime
) -> tuple[list[dict], str | None]:
    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    temps = hourly.get("temperature_2m", [])
    humidity = hourly.get("relative_humidity_2m", [])
    pressure = hourly.get("pressure_msl", [])
    dew_point = hourly.get("dew_point_2m", [])
    wind_speed = hourly.get("wind_speed_10m", [])
    clouds = hourly.get("cloud_cover", [])
    # Campos novos para seeing/transparência; podem faltar em caches antigos.
    visibility = hourly.get("visibility", [])
    wind_120m = hourly.get("wind_speed_120m", [])
    wind_180m = hourly.get("wind_speed_180m", [])

    forecast = []
    now_utc = datetime.now(UTC)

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
            wind_upper = average_upper_wind(_safe_get(wind_120m, i), _safe_get(wind_180m, i))
            seeing = estimate_seeing(_safe_get(wind_speed, i), wind_upper)
            transparency = estimate_transparency(
                _safe_get(clouds, i),
                _safe_get(visibility, i),
                _safe_get(humidity, i),
                _safe_get(temps, i),
                _safe_get(dew_point, i),
            )
            # Veredicto rápido do céu (3 níveis) — coluna própria da tabela;
            # None quando a nuvem falta (cache antigo) esconde a célula.
            sky = sky_status(_safe_get(clouds, i))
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
                    "seeing": seeing,
                    "transparency": transparency,
                    # Chaves i18n dos rótulos acima (a interface traduz quando
                    # disponível; os rótulos PT ficam como fallback).
                    "seeing_key": SEEING_KEYS.get(seeing),
                    "transparency_key": TRANSPARENCY_KEYS.get(transparency),
                    "status": sky,
                    "status_key": SKY_KEYS.get(sky) if sky else None,
                }
            )

    last_update_local = to_local_time(last_update_utc, local_tz)
    return (
        forecast,
        last_update_local.strftime("%Y-%m-%d %H:%M:%S") if last_update_local else None,
    )


@weather_bp.route("/")
@login_required
def index():
    """Apresenta a interface de previsão meteorológica astronómica."""
    locations = Location.query.filter_by(user_id=current_user.id).all()
    return render_template("weather/index.html", locations=locations)


@weather_bp.route("/api_data")
@login_required
def api_data():
    """Obtém previsões meteorológicas horárias com cache TTL persistente em BD."""
    location_id = request.args.get("location_id")
    location = None
    if location_id and location_id != "default":
        location = Location.query.filter_by(id=location_id, user_id=current_user.id).first()

    if not location:
        location = LocationService.get_current_location()

    lat = float(location.latitude)
    lon = float(location.longitude)
    local_tz = get_zoneinfo(getattr(location, "timezone", None))
    cache_key = f"weather:{lat:.3f}:{lon:.3f}"
    ttl_seconds = int(current_app.config.get("WEATHER_CACHE_TTL", WEATHER_CACHE_TTL_SECONDS))

    try:
        cached = ExternalCacheService.get(cache_key)
        if isinstance(cached, dict) and "data" in cached:
            data = cached["data"]
            last_update = str(cached.get("last_update") or datetime.now(UTC).isoformat())
            last_update_utc = datetime.fromisoformat(last_update)
            if last_update_utc.tzinfo is None:
                last_update_utc = last_update_utc.replace(tzinfo=UTC)
            cache_hit = True
        else:
            url = "https://api.open-meteo.com/v1/forecast"
            params = {
                "latitude": lat,
                "longitude": lon,
                "hourly": "temperature_2m,relative_humidity_2m,cloud_cover,visibility,wind_speed_10m,wind_speed_120m,wind_speed_180m,pressure_msl,dew_point_2m",
                "timezone": "UTC",
                "forecast_days": 2,
            }
            resp = safe_get(url, params=params)
            data = resp.json()

            last_update_utc = datetime.now(UTC)
            last_update = last_update_utc.isoformat()
            config = SystemSetting.query.filter_by(key="WEATHER_LAST_UPDATE").first()
            if not config:
                config = SystemSetting(key="WEATHER_LAST_UPDATE", value=last_update)
                db.session.add(config)
            else:
                config.value = last_update
            db.session.commit()

            ExternalCacheService.set(
                cache_key,
                {"data": data, "last_update": last_update},
                ttl_seconds=ttl_seconds,
            )
            cache_hit = False

        forecast, last_update_local = _build_weather_forecast(
            data, local_tz=local_tz, last_update_utc=last_update_utc
        )
        return jsonify(
            {
                "forecast": forecast,
                "last_update": last_update,
                "last_update_local": last_update_local,
                "timezone": getattr(local_tz, "key", str(local_tz)),
                "cached": cache_hit,
                "source": "Open-Meteo",
            }
        )
    except Exception:
        logger.exception("Erro ao obter dados meteorológicos para (%s, %s)", lat, lon)
        # error_key permite ao cliente traduzir o erro (fallback PT no "error").
        return jsonify(
            {
                "error": "Não foi possível obter os dados meteorológicos.",
                "error_key": "weather_fetch_error",
            }
        ), 500
