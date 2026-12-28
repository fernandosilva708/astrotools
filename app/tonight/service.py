# SPDX-License-Identifier: GPL-2.0-only
"""Serviço de agregação do painel "Esta Noite".

Combina efemérides (Sol, Lua, planetas, Messier), meteorologia (Open-Meteo)
e passes da ISS num único dicionário pronto a renderizar, com cache
persistente em ``ExternalCache`` (chave ``tonight:{lat}:{lon}:{data}``,
TTL de 15 minutos) para evitar recalcularem-se as efemérides a cada pedido.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import UTC, datetime, timedelta
from typing import TypedDict

from skyfield.api import wgs84

from app.catalog import PLANET_TARGETS, classify_target, messier_entries
from app.ephemeris.moon import (
    NEW_MOON_EPOCH_JD,
    SYNODIC_MONTH_DAYS,
    moon_phase_key,
    moon_phase_name,
    next_moon_phases,
)
from app.ephemeris.service import (
    EphemerisDataUnavailable,
    earth,
    get_iss,
    planets,
    ts,
)
from app.ephemeris.sun import altitude_of as _altitude_of
from app.ephemeris.sun import crossings as _crossings
from app.ephemeris.sun import hours_between as _hours_between
from app.ephemeris.sun import solar_dark_window
from app.jobs import ExternalCacheService
from app.utils import i18n_reason
from app.weather.quality import (
    SEEING_KEYS,
    TRANSPARENCY_KEYS,
    average_upper_wind,
    estimate_seeing,
    estimate_transparency,
)

logger = logging.getLogger(__name__)

# Cache TTL: 15 minutos (suficiente para uma sessão de observação).
TONIGHT_CACHE_TTL_SECONDS = 900

# Altitude mínima para considerar um alvo observável (horizonte + atmosfera).
MIN_TARGET_ALTITUDE = 10.0

# Resolução dos "mini gráficos" de altitude ao longo da janela escura.
CHART_STEP_MINUTES = 15

# Aliases privados mantidos por compatibilidade com os testes existentes;
# o ciclo lunar vive agora em ``app/ephemeris/moon.py`` (fonte única).
_moon_phase_name = moon_phase_name
_moon_phase_key = moon_phase_key


class _MeteorShower(TypedDict):
    """Chuva de meteoros: período ativo ``(mês, dia)``, pico e ZHR."""

    name: str
    start: tuple[int, int]
    end: tuple[int, int]
    peak: str
    zhr: int


# Chuvas de meteoros principais (período ativo + pico), para alertas estáticos.
METEOR_SHOWERS: list[_MeteorShower] = [
    {"name": "Quadrântidas", "start": (12, 28), "end": (1, 12), "peak": "03 Jan", "zhr": 110},
    {"name": "Líridas", "start": (4, 16), "end": (4, 25), "peak": "22 Abr", "zhr": 18},
    {"name": "Éta-Aquáridas", "start": (4, 19), "end": (5, 28), "peak": "06 Mai", "zhr": 50},
    {"name": "Perseidas", "start": (7, 17), "end": (8, 24), "peak": "12 Ago", "zhr": 100},
    {"name": "Órionidas", "start": (10, 2), "end": (11, 7), "peak": "21 Out", "zhr": 20},
    {"name": "Leónidas", "start": (11, 6), "end": (11, 30), "peak": "17 Nov", "zhr": 15},
    {"name": "Géminidas", "start": (12, 4), "end": (12, 17), "peak": "14 Dez", "zhr": 150},
    {"name": "Úrsidas", "start": (12, 17), "end": (12, 26), "peak": "22 Dez", "zhr": 10},
]

# Chaves meteorológicas pedidas ao Open-Meteo (inclui vento em altitude e
# visibilidade para os cálculos de seeing/transparência em app.weather.quality).
_WEATHER_HOURLY_FIELDS = (
    "cloud_cover,temperature_2m,relative_humidity_2m,wind_speed_10m,"
    "wind_speed_120m,wind_speed_180m,visibility,dew_point_2m"
)


def _to_local(time_obj, local_tz) -> datetime:
    """Converte um ``Time`` de Skyfield (ou datetime UTC) para o fuso local."""
    if hasattr(time_obj, "utc_datetime"):
        dt = time_obj.utc_datetime()
    else:
        dt = time_obj
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(local_tz)


def _fmt_hm(time_obj, local_tz) -> str:
    """Formata um instante como ``HH:MM`` no fuso local."""
    if time_obj is None:
        # Sem cruzamento (ex.: sol de meia-noite/polar no Verão): sem hora.
        return "—"
    try:
        return _to_local(time_obj, local_tz).strftime("%H:%M")
    except (ValueError, OverflowError):
        return "—"


def _fmt_phase_when(moment, local_tz) -> str:
    """Formata o instante de uma fase lunar como ``DD/MM HH:MM`` no fuso local.

    Delega na função partilhada ``format_phase_when`` (timezone_utils),
    usada também pelo planeador de sessão.
    """
    from app.timezone_utils import format_phase_when

    return format_phase_when(moment, local_tz)


def _observer(lat: float, lon: float, elev_m: float = 0.0):
    """Cria o observador Skyfield para as coordenadas dadas."""
    return earth + wgs84.latlon(latitude_degrees=lat, longitude_degrees=lon, elevation_m=elev_m)


def _sun_events(observer, t_start, t_end) -> dict:
    """Encontra o nascer e o pôr do Sol dentro do intervalo de 24 horas."""

    def sun_alt(t):
        return _altitude_of(planets["sun"], observer, t)

    crossings = _crossings(sun_alt, t_start, t_end, 0.0)
    sunrise = next((t for t, up in crossings if up), None)
    sunset = next((t for t, up in crossings if not up), None)
    return {"sunrise": sunrise, "sunset": sunset}


def _moon_info(observer, t_start, t_end, local_tz) -> dict:
    """Calcula fase, iluminação, idade, nascer/pôr da Lua e se está visível."""
    info: dict = {
        "phase_name": "—",
        "phase_key": None,
        "illumination": None,
        "age_days": None,
        "rise": None,
        "set": None,
        "up_during_dark": False,
    }
    try:
        moon = planets["moon"]
        sun = planets["sun"]

        # Iluminação a partir da elongação Sol-Terra-Lua (apparente).
        mid = t_start + (t_end - t_start) / 2
        moon_geocentric = observer.at(mid).observe(moon).apparent()
        sun_geocentric = observer.at(mid).observe(sun).apparent()
        elong = moon_geocentric.separation_from(sun_geocentric).degrees
        illumination = (1 - math.cos(math.radians(elong))) / 2
        info["illumination"] = round(illumination * 100)

        # Idade lunar: dias desde o epoch de lua nova conhecida (JD TT).
        age = (float(mid.tt) - NEW_MOON_EPOCH_JD) % SYNODIC_MONTH_DAYS
        info["age_days"] = round(age, 1)
        info["phase_name"] = _moon_phase_name(age)
        info["phase_key"] = _moon_phase_key(age)

        # Nascer/pôr da Lua (cruzamentos de 0° de altitude).
        def moon_alt(t):
            return _altitude_of(moon, observer, t)

        crossings = _crossings(moon_alt, t_start, t_end, 0.0)
        ups = [t for t, up in crossings if up]
        downs = [t for t, up in crossings if not up]
        info["rise"] = ups[0] if ups else None
        info["set"] = downs[0] if downs else None

        # A Lua está em algum momento acima do horizonte na janela?
        samples = 8
        for i in range(samples + 1):
            t = t_start + (t_end - t_start) * (i / samples)
            if moon_alt(t) > 0:
                info["up_during_dark"] = True
                break
    except Exception:
        logger.warning("Falha ao calcular informações da Lua.", exc_info=True)
    return info


def _fetch_weather(lat: float, lon: float) -> dict | None:
    """Obtém a previsão horária do Open-Meteo (nuvens, humidade, vento, temp)."""
    try:
        from app.utils import safe_get

        resp = safe_get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "hourly": _WEATHER_HOURLY_FIELDS,
                "timezone": "UTC",
                "forecast_days": 2,
            },
            timeout=15,
        )
        return resp.json()
    except Exception:
        logger.warning("Falha ao obter dados meteorológicos.", exc_info=True)
        return None


def _build_weather_summary(weather: dict | None, local_tz) -> dict:
    """Filtra a previsão horária para a janela escura e resume as condições."""
    summary: dict = {
        "hourly": [],
        "avg_clouds": None,
        "status": "Sem dados",
        "status_key": "weather_status_no_data",
        "source": "Open-Meteo",
    }
    if not weather:
        return summary

    hourly = weather.get("hourly", {})
    times = hourly.get("time", [])
    clouds_list = hourly.get("cloud_cover", [])
    temps = hourly.get("temperature_2m", [])
    humidity = hourly.get("relative_humidity_2m", [])
    wind = hourly.get("wind_speed_10m", [])
    # Campos opcionais para seeing/transparência (cache antigo pode não os ter).
    dew_point = hourly.get("dew_point_2m", [])
    visibility = hourly.get("visibility", [])
    wind_120m = hourly.get("wind_speed_120m", [])
    wind_180m = hourly.get("wind_speed_180m", [])

    now_utc = datetime.now(UTC)
    for i, raw_time in enumerate(times):
        try:
            hour_utc = datetime.fromisoformat(str(raw_time))
        except ValueError:
            continue
        if hour_utc.tzinfo is None:
            hour_utc = hour_utc.replace(tzinfo=UTC)
        else:
            hour_utc = hour_utc.astimezone(UTC)
        if hour_utc < now_utc:
            continue
        try:
            clouds = float(clouds_list[i]) if i < len(clouds_list) else None
        except (TypeError, ValueError):
            # O Open-Meteo pode devolver ``null`` em horas sem dados.
            clouds = None
        if clouds is None:
            continue
        wind_val = float(wind[i]) if i < len(wind) else 0.0
        wind_upper = average_upper_wind(
            float(wind_120m[i]) if i < len(wind_120m) else None,
            float(wind_180m[i]) if i < len(wind_180m) else None,
        )
        local_hour = hour_utc.astimezone(local_tz)
        seeing = estimate_seeing(wind_val, wind_upper)
        transparency = estimate_transparency(
            clouds,
            float(visibility[i]) if i < len(visibility) else None,
            float(humidity[i]) if i < len(humidity) else None,
            float(temps[i]) if i < len(temps) else None,
            float(dew_point[i]) if i < len(dew_point) else None,
        )
        summary["hourly"].append(
            {
                "time": local_hour.strftime("%H:%M"),
                "clouds": int(clouds),
                "temp": f"{temps[i]}°C" if i < len(temps) else "—",
                "humidity": f"{humidity[i]}%" if i < len(humidity) else "—",
                "wind": f"{wind_val:.0f} km/h",
                "seeing": seeing,
                "transparency": transparency,
                # Chaves i18n dos rótulos acima (caches antigos podem não as
                # ter; o template mantém o rótulo PT como fallback).
                "seeing_key": SEEING_KEYS.get(seeing),
                "transparency_key": TRANSPARENCY_KEYS.get(transparency),
            }
        )
        if len(summary["hourly"]) >= 14:
            break

    if summary["hourly"]:
        avg = sum(h["clouds"] for h in summary["hourly"]) / len(summary["hourly"])
        summary["avg_clouds"] = round(avg)
        if avg < 25:
            summary["status"] = "Céu propício"
            summary["status_key"] = "weather_status_favorable"
        elif avg < 55:
            summary["status"] = "Nuvens intermitentes"
            summary["status_key"] = "weather_status_intermittent"
        else:
            summary["status"] = "Céu encoberto"
            summary["status_key"] = "weather_status_overcast"
    return summary


def _sample_target_curve(body, observer, window_start, window_end) -> tuple[float, object, list]:
    """Amostra a altitude de um alvo na janela escura em passos de 15 minutos.

    Devolve ``(altitude_maxima, tempo_de_culminacao, pontos_do_gráfico)``.
    Os pontos são ``[minutos_desde_o_inicio, altitude]`` para o mini gráfico.
    """
    if window_start is None or window_end is None:
        return -90.0, None, []
    total_minutes = _hours_between(window_start, window_end) * 60.0
    points: list[list[float]] = []
    best_alt = -90.0
    best_time = None
    elapsed = 0.0
    while elapsed <= total_minutes:
        sample_time = window_start + timedelta(minutes=elapsed)
        try:
            alt = _altitude_of(body, observer, sample_time)
        except Exception:
            alt = -90.0
        points.append([round(elapsed), round(alt, 1)])
        if alt > best_alt:
            best_alt = alt
            best_time = sample_time
        elapsed += CHART_STEP_MINUTES
    return best_alt, best_time, points


def _curve_minutes(window_start, window_end) -> list[float]:
    """Instantes (minutos desde o início da janela escura) do mini gráfico."""
    if window_start is None or window_end is None:
        return []
    total_minutes = _hours_between(window_start, window_end) * 60.0
    minutes: list[float] = []
    elapsed = 0.0
    while elapsed <= total_minutes:
        minutes.append(elapsed)
        elapsed += CHART_STEP_MINUTES
    return minutes


def _target_entry(
    name,
    is_planet,
    magnitude,
    size_arcmin,
    alt_now_deg,
    az_now_deg,
    max_alt,
    culmination,
    chart,
    local_tz,
) -> dict | None:
    """Monta o dicionário de um alvo (ou ``None`` se estiver demasiado baixo)."""
    if max_alt < MIN_TARGET_ALTITUDE and alt_now_deg < MIN_TARGET_ALTITUDE:
        return None
    # Fotografável: planetas e objetos com tamanho dentro do campo do Seestar.
    photographable = is_planet or (size_arcmin is not None and size_arcmin <= 90)
    return {
        "name": name,
        "is_planet": is_planet,
        "magnitude": magnitude,
        "size_arcmin": size_arcmin,
        "class": "planeta" if is_planet else classify_target(magnitude),
        "photographable": photographable,
        "alt_now": round(float(alt_now_deg), 1),
        "az_now": round(float(az_now_deg), 1),
        "max_alt": round(float(max_alt), 1),
        "culmination": _fmt_hm(culmination, local_tz) if culmination is not None else "—",
        "chart": chart,
        "photographed": False,
    }


def _build_targets_batch(
    observer, window_start, window_end, local_tz, planet_specs, star_specs, now
) -> list[dict] | None:
    """Caminho vectorizado: pilha de ``Star`` e vector de instantes por planeta.

    Devolve ``None`` se a avaliação empilhada falhar (observadores simulados
    com formas inesperadas, falha de cálculo), para o chamador usar o caminho
    escalar — a degradação graciosa mantém-se exactamente igual.
    """
    import numpy as np

    from app.ephemeris.catalog_plan import catalog_altitude_series, catalog_altitudes
    from app.ephemeris.planet_plan import body_altitudes_over

    minutes = _curve_minutes(window_start, window_end)
    try:
        sample_times = [window_start + timedelta(minutes=m) for m in minutes] if minutes else []
    except Exception:
        logger.debug("Falha ao construir os instantes do mini gráfico.", exc_info=True)
        return None

    targets: list[dict] = []

    # Estrelas do catálogo/BD: uma avaliação empilhada por instante.
    if star_specs:
        star_dicts = [{"name": name, "ra": ra, "dec": dec} for name, ra, dec, _m, _s in star_specs]
        alt_nows, az_nows = catalog_altitudes(observer, star_dicts, now)
        if alt_nows is None or az_nows is None:
            return None
        if sample_times:
            series = catalog_altitude_series(observer, star_dicts, sample_times)
            if series is None or series.shape != (len(minutes), len(star_specs)):
                return None
        else:
            series = np.zeros((0, len(star_specs)))
        for j, (name, _ra, _dec, magnitude, size_arcmin) in enumerate(star_specs):
            if minutes:
                column = series[:, j]
                best_idx = int(np.argmax(column))
                max_alt = float(column[best_idx])
                culmination = sample_times[best_idx]
                chart = [
                    [round(minute), round(float(alt), 1)]
                    for minute, alt in zip(minutes, column.tolist(), strict=True)
                ]
            else:
                max_alt, culmination, chart = -90.0, None, []
            entry = _target_entry(
                name,
                False,
                magnitude,
                size_arcmin,
                float(alt_nows[j]),
                float(az_nows[j]),
                max_alt,
                culmination,
                chart,
                local_tz,
            )
            if entry is not None:
                targets.append(entry)

    # Planetas: um vector de instantes por planeta (o corpo não é empilhável).
    for name, body, _magnitude, _size in planet_specs:
        try:
            alt_now, az_now, _ = observer.at(now).observe(body).apparent().altaz()
        except Exception:
            logger.debug("Falha ao calcular alvo %s.", name, exc_info=True)
            continue
        if minutes:
            try:
                alts = body_altitudes_over(observer, body, window_start, [int(m) for m in minutes])
                column = np.asarray(alts, dtype=float)
                if column.shape != (len(minutes),):
                    raise ValueError("série de altitudes com forma inesperada")
                best_idx = int(np.argmax(column))
                max_alt = float(column[best_idx])
                culmination = sample_times[best_idx]
                chart = [
                    [round(minute), round(float(alt), 1)]
                    for minute, alt in zip(minutes, column.tolist(), strict=True)
                ]
            except Exception:
                # Desalinhamento improvável: caminho escalar só para este alvo.
                max_alt, culmination, chart = _sample_target_curve(
                    body, observer, window_start, window_end
                )
        else:
            max_alt, culmination, chart = -90.0, None, []
        entry = _target_entry(
            name,
            True,
            None,
            None,
            float(alt_now.degrees),
            float(az_now.degrees),
            max_alt,
            culmination,
            chart,
            local_tz,
        )
        if entry is not None:
            targets.append(entry)

    return targets


def _build_targets_scalar(observer, window_start, window_end, local_tz, bodies) -> list[dict]:
    """Caminho escalar de referência (também fallback da avaliação em lote)."""
    from datetime import UTC, datetime

    now_datetime = datetime.now(UTC)
    now = ts.utc(
        now_datetime.year,
        now_datetime.month,
        now_datetime.day,
        now_datetime.hour,
        now_datetime.minute,
    )
    targets: list[dict] = []
    for name, body, magnitude, size_arcmin, is_planet in bodies:
        try:
            alt_now, az_now, _ = observer.at(now).observe(body).apparent().altaz()
            max_alt, culmination, chart = _sample_target_curve(
                body, observer, window_start, window_end
            )
        except Exception:
            logger.debug("Falha ao calcular alvo %s.", name, exc_info=True)
            continue
        entry = _target_entry(
            name,
            is_planet,
            magnitude,
            size_arcmin,
            float(alt_now.degrees),
            float(az_now.degrees),
            max_alt,
            culmination,
            chart,
            local_tz,
        )
        if entry is not None:
            targets.append(entry)
    return targets


def _build_targets(observer, window_start, window_end, local_tz) -> list[dict]:
    """Lista planetas e objetos Messier observáveis na janela escura."""
    from skyfield.api import Star

    from app.models import CelestialObject

    # Fontes: planetas do kernel DE440 + catálogo da BD (ou Messier em memória).
    planet_specs: list[tuple[str, object, float | None, float | None]] = []
    try:
        for name, key in PLANET_TARGETS:
            planet_specs.append((name, planets[key], None, None))
    except Exception:
        logger.warning("Falha ao aceder aos planetas do kernel DE440.", exc_info=True)
        planet_specs = []

    star_specs: list[tuple[str, float, float, float | None, float | None]] = []
    try:
        db_objects = CelestialObject.query.all()
    except Exception:
        db_objects = []
    if db_objects:
        for obj in db_objects:
            star_specs.append((obj.name, obj.ra, obj.dec, obj.magnitude, obj.size_arcmin))
    else:
        for entry in messier_entries():
            star_specs.append(
                (
                    entry["name"],
                    entry["ra"],
                    entry["dec"],
                    entry["magnitude"],
                    entry["size_arcmin"],
                )
            )

    now_datetime = datetime.now(UTC)
    now = ts.utc(
        now_datetime.year,
        now_datetime.month,
        now_datetime.day,
        now_datetime.hour,
        now_datetime.minute,
    )

    targets = _build_targets_batch(
        observer, window_start, window_end, local_tz, planet_specs, star_specs, now
    )
    if targets is None:
        # Degradação: caminho escalar original, alvo a alvo.
        bodies: list[tuple[str, object, float | None, float | None, bool]] = [
            (name, body, magnitude, size_arcmin, True)
            for name, body, magnitude, size_arcmin in planet_specs
        ] + [
            (
                name,
                Star(ra_hours=ra, dec_degrees=dec),
                magnitude,
                size_arcmin,
                False,
            )
            for name, ra, dec, magnitude, size_arcmin in star_specs
        ]
        targets = _build_targets_scalar(observer, window_start, window_end, local_tz, bodies)

    # Planetas primeiro, depois por altitude máxima na janela (mais observáveis).
    targets.sort(key=lambda t: (not t["is_planet"], -t["max_alt"]))
    return targets


_MESSIER_NUMBER_RE = re.compile(r"^\s*(?:messier|m)?\s*(\d{1,3})\b", re.IGNORECASE)


def _photographed_messier_names() -> set[str]:
    """Cruza a galeria com o catálogo Messier e devolve os alvos já fotografados."""
    from app.models import GalleryImage

    photographed: set[str] = set()
    try:
        rows = GalleryImage.query.with_entities(GalleryImage.target_name, GalleryImage.title).all()
    except Exception:
        logger.warning("Falha ao cruzar galeria com o catálogo Messier.", exc_info=True)
        return photographed

    for target_name, title in rows:
        for raw in (target_name, title):
            if not raw:
                continue
            match = _MESSIER_NUMBER_RE.match(str(raw))
            if match:
                number = int(match.group(1))
                if 1 <= number <= 110:
                    photographed.add(f"M{number}")
    return photographed


def _build_iss_passes(observer, window_start, window_end, local_tz) -> list[dict]:
    """Procura passes da ISS acima de 10° na janela escura via ``find_discrete``.

    A ISS é um satélite geocêntrico (TLE); para a observar topocêntricamente
    compõe-se ``earth + iss`` (posição baricêntrica do satélite).
    """
    passes: list[dict] = []
    if window_start is None or window_end is None:
        return passes
    try:
        iss = get_iss()
    except Exception:
        logger.warning("Falha ao obter TLE da ISS.", exc_info=True)
        return passes
    if iss is None:
        return passes

    try:
        iss_bary = earth + iss

        def iss_alt(t):
            return _altitude_of(iss_bary, observer, t)

        crossings = _crossings(
            iss_alt, window_start, window_end, MIN_TARGET_ALTITUDE, step_minutes=0.5
        )
    except Exception:
        logger.warning("Falha ao procurar passes da ISS.", exc_info=True)
        return passes

    # Agrupa cruzamentos ascendentes/descendentes em pares (início/fim do passe).
    i = 0
    while i < len(crossings) - 1 and len(passes) < 6:
        start_t, start_up = crossings[i]
        end_t, end_up = crossings[i + 1]
        # Verifica se o par é ascendente -> descendente (um passe completo).
        if start_up and not end_up:
            try:
                # Amostra o passe de 30 em 30 segundos para apanhar o pico.
                duration_days = end_t - start_t
                samples = 12
                best = (-90.0, None)
                for k in range(samples + 1):
                    t_k = start_t + duration_days * (k / samples)
                    alt_k, _, dist_k = observer.at(t_k).observe(iss_bary).apparent().altaz()
                    if float(alt_k.degrees) > best[0]:
                        best = (float(alt_k.degrees), float(dist_k.km))
                max_alt = best[0]
                alt_start, az_start, _ = observer.at(start_t).observe(iss_bary).apparent().altaz()
                alt_end, az_end, _ = observer.at(end_t).observe(iss_bary).apparent().altaz()
                direction = f"{_compass(az_start.degrees)} → {_compass(az_end.degrees)}"
            except Exception:
                max_alt = 0.0
                direction = "—"
                best = (0.0, None)
            passes.append(
                {
                    "start": _fmt_hm(start_t, local_tz),
                    "end": _fmt_hm(end_t, local_tz),
                    "max_alt": round(max_alt, 1),
                    "max_magnitude": _iss_magnitude(best[1]),
                    "direction": direction,
                    "duration_min": round(_hours_between(start_t, end_t) * 60.0),
                }
            )
            i += 2
        else:
            i += 1
    return passes


def _iss_magnitude(min_distance_km: float | None) -> float | None:
    """Estima a magnitude aparente máxima da ISS a partir da distância mínima.

    A ISS brilha tipicamente entre −4 e 0 magnitudes; o brilho diminui com a
    distância (aproximação: −3.0 mag a 400 km, +5 log₁₀(d/400)).
    """
    if not min_distance_km or min_distance_km <= 0:
        return None
    return round(-3.0 + 5.0 * math.log10(min_distance_km / 400.0), 1)


def _compass(azimuth_degrees: float) -> str:
    """Converte azimuth em ponto cardeal (N, NE, E, ...)."""
    directions = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]
    index = int((azimuth_degrees % 360) / 45 + 0.5) % 8
    return directions[index]


def _active_meteor_showers(local_date: datetime) -> list[dict]:
    """Filtra as chuvas de meteoros ativas na data local dada."""
    active = []
    month, day = local_date.month, local_date.day
    for shower in METEOR_SHOWERS:
        start_month, start_day = shower["start"]
        end_month, end_day = shower["end"]
        # Intervalos que atravessam a virada do ano (ex: Quadrântidas).
        if start_month > end_month:
            is_active = (month, day) >= (start_month, start_day) or (month, day) <= (
                end_month,
                end_day,
            )
        else:
            is_active = (start_month, start_day) <= (month, day) <= (end_month, end_day)
        if is_active:
            active.append(
                {
                    "type": "chuva_meteoros",
                    "name": shower["name"],
                    "peak": shower["peak"],
                    "zhr": shower["zhr"],
                }
            )
    return active


# Chaves i18n dos rótulos do veredicto (uma por nível do semáforo).
_VERDICT_LABELS: dict[str, tuple[str, str]] = {
    # nível → (rótulo PT visível, chave i18n para o motor de tradução)
    "green": ("Noite propícia", "tonight_verdict_green"),
    "yellow": ("Noite regular", "tonight_verdict_yellow"),
    "red": ("Noite desfavorável", "tonight_verdict_red"),
}


def _verdict_label(level: str) -> str:
    return _VERDICT_LABELS[level][0]


def _verdict_label_key(level: str) -> str:
    return _VERDICT_LABELS[level][1]


def _verdict(dark: dict, weather_summary: dict, moon: dict) -> dict:
    """Semáforo rápido: verde (propício), amarelo (regular), vermelho (ruim)."""
    reasons: list[dict] = []
    if dark["start"] is None or dark["hours"] <= 0:
        return {
            "level": "red",
            "label": "Sem escuridão",
            "label_key": "tonight_label_no_dark",
            "reasons": [
                i18n_reason(
                    "Não há janela escura astronómica nas próximas 24 horas.",
                    "tonight_reason_no_dark_window",
                )
            ],
        }

    hours_txt = f"{dark['hours']:.1f}"
    reasons.append(
        i18n_reason(
            f"{hours_txt} horas de escuridão astronómica (Sol < −18°).",
            "tonight_reason_dark_hours",
            hours=hours_txt,
        )
    )
    avg_clouds = weather_summary.get("avg_clouds")
    if avg_clouds is None:
        level = "yellow"
        reasons.append(
            i18n_reason("Sem dados meteorológicos disponíveis.", "tonight_reason_no_weather")
        )
    elif avg_clouds < 25:
        level = "green"
        reasons.append(i18n_reason("Céu mayoritariamente desimpedido.", "tonight_reason_clear_sky"))
    elif avg_clouds < 55:
        level = "yellow"
        reasons.append(
            i18n_reason(
                f"Cobertura de nuvens média de {avg_clouds}%.",
                "tonight_reason_avg_clouds",
                clouds=avg_clouds,
            )
        )
    else:
        level = "red"
        reasons.append(
            i18n_reason(
                f"Céu encoberto ({avg_clouds}% de nuvens).",
                "tonight_reason_overcast",
                clouds=avg_clouds,
            )
        )

    if moon.get("illumination") is not None and moon["illumination"] > 85:
        if moon.get("up_during_dark"):
            reasons.append(
                i18n_reason(
                    "Lua muito iluminada durante a noite — favorece planetares, penaliza galáxias.",
                    "tonight_reason_bright_moon_up",
                )
            )
            if level == "green":
                level = "yellow"
        else:
            reasons.append(
                i18n_reason(
                    "Lua Cheia mas abaixo do horizonte — noite boa para céu profundo.",
                    "tonight_reason_bright_moon_down",
                )
            )
    return {
        "level": level,
        "label": _verdict_label(level),
        "label_key": _verdict_label_key(level),
        "reasons": reasons,
    }


def build_tonight(
    lat: float, lon: float, location_name: str, elev_m: float = 0.0, local_tz=None
) -> dict:
    """Constrói (com cache) o agregado completo do painel "Esta Noite"."""
    from app.timezone_utils import get_zoneinfo

    tz = local_tz or get_zoneinfo(None)
    now_utc = datetime.now(UTC)
    night_key_date = now_utc.astimezone(tz).date().isoformat()
    cache_key = f"tonight:{lat:.4f}:{lon:.4f}:{night_key_date}"

    try:
        cached = ExternalCacheService.get(cache_key)
        if isinstance(cached, dict) and cached.get("version") == 1:
            return cached
    except Exception:
        logger.debug("Cache 'tonight' indisponível.", exc_info=True)

    try:
        observer = _observer(lat, lon, elev_m)
        t_start = ts.utc(now_utc.year, now_utc.month, now_utc.day, now_utc.hour, now_utc.minute)
        t_end = t_start + timedelta(hours=24)

        # Janela escura partilhada com o planeador (app.ephemeris.sun); o fuso
        # local já não é argumento — a formatação local faz-se na apresentação.
        dark = solar_dark_window(observer, now_utc)
        sun_events = _sun_events(observer, t_start, t_end)
        window_start = dark["start"] if dark["start"] is not None else t_start
        window_end = dark["end"] if dark["end"] is not None else t_end

        # Countdown para o próximo crepusculo astronómico (se ainda não escureceu).
        countdown_minutes = None
        if dark["start"] is not None and dark["start"] > t_start:
            countdown_minutes = int(_hours_between(t_start, dark["start"]) * 60)

        weather = _fetch_weather(lat, lon)
        weather_summary = _build_weather_summary(weather, tz)
        moon = _moon_info(observer, window_start, window_end, tz)

        # Calendário lunar: próximas fases principais (módulo partilhado
        # app.ephemeris.moon, sem kernel DE440). Campo opcional no payload —
        # caches antigos podem não o ter e o template degrada graciosamente.
        try:
            moon["next_phases"] = [
                {
                    "phase_name": p["phase_name"],
                    "phase_key": p["phase_key"],
                    "when": _fmt_phase_when(p["moment"], tz),
                }
                for p in next_moon_phases(now_utc.replace(tzinfo=None))
            ]
        except Exception:
            logger.warning("Falha ao calcular o calendário lunar.", exc_info=True)

        targets = _build_targets(observer, window_start, window_end, tz)

        # Cruzamento com a galeria: marcar alvos já fotografados.
        photographed = _photographed_messier_names()
        for target in targets:
            if target["name"] in photographed:
                target["photographed"] = True

        iss_passes = _build_iss_passes(observer, window_start, window_end, tz)
        showers = _active_meteor_showers(now_utc.astimezone(tz))

        messier_total = 110
        messier_photographed = len(photographed & {f"M{n}" for n in range(1, 111)})

        result = {
            "version": 1,
            "generated_at": now_utc.isoformat(timespec="seconds"),
            "location": {"name": location_name, "lat": round(lat, 4), "lon": round(lon, 4)},
            "dark": {
                "start": _fmt_hm(window_start, tz) if dark["start"] is not None else "—",
                "end": _fmt_hm(window_end, tz) if dark["end"] is not None else "—",
                "hours": dark["hours"],
                "countdown_minutes": countdown_minutes,
            },
            "sun": {
                "sunrise": _fmt_hm(sun_events["sunrise"], tz),
                "sunset": _fmt_hm(sun_events["sunset"], tz),
            },
            "moon": {
                "phase_name": moon["phase_name"],
                "phase_key": moon.get("phase_key"),
                "illumination": moon["illumination"],
                "age_days": moon["age_days"],
                "rise": _fmt_hm(moon["rise"], tz) if moon["rise"] is not None else "—",
                "set": _fmt_hm(moon["set"], tz) if moon["set"] is not None else "—",
                "up_during_dark": moon["up_during_dark"],
                "next_phases": moon.get("next_phases"),
            },
            "verdict": _verdict(dark, weather_summary, moon),
            "weather": weather_summary,
            "targets": targets,
            "iss_passes": iss_passes,
            "events": showers,
            "messier_progress": {
                "photographed": messier_photographed,
                "total": messier_total,
                "pct": round(messier_photographed / messier_total * 100, 1),
            },
        }
    except EphemerisDataUnavailable:
        raise
    except Exception:
        logger.exception("Falha inesperada ao construir o painel 'Esta Noite'.")
        raise

    try:
        ExternalCacheService.set(cache_key, result, ttl_seconds=TONIGHT_CACHE_TTL_SECONDS)
    except Exception:
        logger.debug("Não foi possível guardar o cache 'tonight'.", exc_info=True)
    return result
