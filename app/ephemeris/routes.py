# SPDX-License-Identifier: GPL-2.0-only
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from flask import Blueprint, jsonify, render_template, request
from flask_login import current_user, login_required
from skyfield.api import wgs84

from app.catalog import messier_entries
from app.decorators import admin_required
from app.ephemeris.airmass import airmass
from app.ephemeris.moon import moon_altaz, moon_phase_at, moon_rise_set
from app.ephemeris.passes import PASS_MIN_ALTITUDE_DEGREES, find_passes
from app.ephemeris.service import (
    ISS_NAME,
    MOON_TARGET_NAMES,
    PLANET_KEYS,
    SUGGESTED_TARGET_NAMES,
    EphemerisDataUnavailable,
    calculate_iss_distance_au,
    earth,
    get_body_object,
    get_iss,
    get_satellite,
    list_satellites,
    loader,
    planets,
    ts,
    update_de440_kernel,
    update_mpc_data,
)
from app.ephemeris.sun import altitude_of, twilight_state
from app.ephemeris.visibility import find_rise_set, find_transit
from app.jobs import ExternalCacheService
from app.observations.suggestions import user_target_suggestions
from app.timezone_utils import format_hm_local, format_phase_when, get_user_timezone
from app.utils import LocationService, format_exposure

logger = logging.getLogger(__name__)

ephemeris_bp = Blueprint("ephemeris", __name__)


def _parse_float(value: Any, default: float, label: str) -> float:
    """Converte um valor numérico do pedido, devolvendo erro claro se inválido."""
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Valor inválido para {label}.") from exc


def _get_request_coordinates(data: dict[str, Any], loc: Any) -> tuple[float, float, float]:
    """Obtém latitude, longitude e altitude do corpo JSON com recurso à localização padrão."""
    lat = _parse_float(data.get("lat"), float(loc.latitude), "latitude")
    lon = _parse_float(data.get("lon"), float(loc.longitude), "longitude")
    elev = _parse_float(
        data.get("elevation", data.get("elev")), float(loc.elevation or 0.0), "altitude"
    )
    if not -90.0 <= lat <= 90.0:
        raise ValueError("A latitude deve estar entre -90 e 90 graus.")
    if not -180.0 <= lon <= 180.0:
        raise ValueError("A longitude deve estar entre -180 e 180 graus.")
    if not -500.0 <= elev <= 100000.0:
        raise ValueError("A altitude deve estar entre -500 e 100000 metros.")
    return lat, lon, elev


@ephemeris_bp.route("/")
@login_required
def index():
    """Apresenta a página principal de cálculo de efemérides."""
    loc = LocationService.get_current_location()
    # Pré-preenche o alvo quando chega de um link externo (ex.: diário de
    # observações: /ephemeris/?target=M31). Limitado para não inflar o DOM.
    prefill_target = request.args.get("target", "").strip()[:80]
    # Sugestões para o datalist do campo alvo: primeiro os corpos suportados
    # pelo cálculo, depois o catálogo Messier completo (fonte única partilhada)
    # e por fim os alvos já observados pelo utilizador (mesma fonte do diário),
    # sem duplicar nomes já sugeridos (comparação sem maiúsculas).
    suggestions = list(SUGGESTED_TARGET_NAMES)
    seen = {name.lower() for name in suggestions}
    for entry in messier_entries():
        if entry["name"].lower() not in seen:
            seen.add(entry["name"].lower())
            suggestions.append(entry["name"])
    for name in user_target_suggestions(current_user.id):
        if name.lower() not in seen:
            seen.add(name.lower())
            suggestions.append(name)
    return render_template(
        "ephemeris/index.html",
        loc=loc,
        prefill_target=prefill_target,
        target_suggestions=suggestions,
    )


@ephemeris_bp.route("/iss")
@login_required
def iss_page():
    """Apresenta a página de acompanhamento da Estação Espacial Internacional."""
    return render_template("ephemeris/iss.html")


@ephemeris_bp.route("/satellites")
@login_required
def satellites_page():
    """Apresenta a página de satélites (grupo stations da Celestrak)."""
    satellites = list_satellites()
    return render_template("ephemeris/satellites.html", satellites=satellites)


@ephemeris_bp.route("/calculate", methods=["POST"])
@login_required
def calculate():
    """Calcula as coordenadas horizontais (altitude e azimute) e equatoriais de um alvo."""
    data = request.get_json(silent=True) or {}
    target_name = str(data.get("target", "")).lower().strip()

    loc = LocationService.get_current_location()
    try:
        lat, lon, elev = _get_request_coordinates(data, loc)
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400

    date_str = str(data.get("date") or datetime.now(UTC).strftime("%Y-%m-%d")).strip()
    try:
        obs_datetime = datetime.fromisoformat(date_str)
        if obs_datetime.tzinfo is None:
            obs_datetime = obs_datetime.replace(tzinfo=UTC)
        else:
            obs_datetime = obs_datetime.astimezone(UTC)
    except ValueError:
        # error_key permite ao cliente traduzir o erro (fallback PT no "message").
        return jsonify(
            {
                "status": "error",
                "message": "Formato de data inválido. Use AAAA-MM-DD.",
                "error_key": "eph_invalid_date",
            }
        ), 400

    try:
        body, body_type = get_body_object(target_name)
        if not body:
            return jsonify(
                {
                    "status": "error",
                    "message": "Objeto não suportado.",
                    "error_key": "eph_unsupported_object",
                }
            ), 404

        t = ts.utc(
            obs_datetime.year,
            obs_datetime.month,
            obs_datetime.day,
            obs_datetime.hour,
            obs_datetime.minute,
            obs_datetime.second,
        )
        topos = wgs84.latlon(latitude_degrees=lat, longitude_degrees=lon, elevation_m=elev)

        observer = None
        if body_type == "satellite":
            # Vector topocêntrico directo: ``satelite - topos`` devolve um ICRF
            # (sem correção de aberração/luz — irrelevante a centenas de km) e
            # o seu método ``altaz`` aplica refacção padrão. NÃO usar
            # ``.apparent()``: só existe em posições astrométricas (resultados
            # de ``observe()``), pelo que rebentava com satélites reais no
            # skyfield 1.55 (os testes simulados mascaravam o bug).
            topocentric = (body - topos).at(t)
            alt, az, distance = topocentric.altaz(temperature_C="standard")
            ra, dec, _ = topocentric.radec()
        else:
            observer = earth + topos
            astrometric = observer.at(t).observe(body)
            apparent = astrometric.apparent()
            alt, az, distance = apparent.altaz()
            ra, dec, _ = apparent.radec()

        payload = {
            "status": "success",
            "target": target_name,
            "ra": f"{ra.hours:.4f}h",
            "dec": f"{dec.degrees:.4f}°",
            "alt": f"{alt.degrees:.4f}°",
            "az": f"{az.degrees:.4f}°",
        }
        # Masa de aire no instante calculado: espessura óptica da atmosfera
        # ao longo da linha de visão (1,00 na vertical; ~38 no horizonte).
        # Abaixo do horizonte o campo é omitido (degradação graciosa).
        current_airmass = airmass(alt.degrees)
        if current_airmass is not None:
            payload["airmass"] = f"{current_airmass:.2f}"
        # A distância só tem significado físico para corpos do Sistema Solar
        # (planetas, satélites, cometas/asteroides MPC). Para estrelas fixas e
        # objetos de céu profundo o Skyfield não tem distância real e devolve
        # um valor sem sentido (ordens de magnitude absurdas) — omite-se o
        # campo e o cliente não mostra a linha.
        if body_type == "satellite":
            payload["distance"] = f"{distance.km:.2f} km"
        elif body_type != "star":
            payload["distance"] = f"{distance.au:.4f} AU"

        # Culminação (transito): instantâneo de altitude máxima nas próximas
        # 24 horas — o melhor instante para observar o alvo. Só faz sentido
        # para corpos com movimento próprio ou fixos (planetas, estrelas,
        # corpos MPC); satélites artificiais têm passos irregulares e já têm
        # página dedicada de acompanhamento. Degradação graciosa: sem kernel
        # ou em falha de cálculo, ``find_transit`` devolve ``(None, None)`` e
        # o cliente omitte as linhas.
        if observer is not None:
            user_tz = get_user_timezone(current_user)
            transit_time, transit_alt = find_transit(observer, body, t)
            if transit_time is not None:
                payload["transit_time"] = format_hm_local(transit_time, user_tz)
                payload["transit_alt"] = f"{transit_alt:.2f}°"
                # Masa de aire no melhor instante: mede a qualidade óptica
                # da culminação (menos atmosfera para atravessar).
                if transit_alt is not None:
                    transit_airmass = airmass(transit_alt)
                    if transit_airmass is not None:
                        payload["transit_airmass"] = f"{transit_airmass:.2f}"
            # Nascer/pôr do alvo nas 24 h seguintes: a janela em que é
            # observável. Cada extremidade pode faltar (ex.: corpo
            # circumpolar sempre acima do horizonte) e é omitida.
            rise_time, set_time = find_rise_set(observer, body, t)
            if rise_time is not None:
                payload["rise"] = format_hm_local(rise_time, user_tz)
            if set_time is not None:
                payload["set"] = format_hm_local(set_time, user_tz)

        if target_name in MOON_TARGET_NAMES:
            # O alvo é a Lua: em vez da posição da Lua (redundante — a Lua é o
            # próprio alvo e a altitude/azimute/nascer/pôr já são os resultados
            # principais), acrescenta-se a fase e a iluminação no instante
            # calculado. Cálculo puro do ciclo sinódico, sem kernel DE440, pelo
            # que aparece mesmo quando o bloco de contaminação seria omitido
            # por falta de kernel.
            try:
                phase = moon_phase_at(obs_datetime.replace(tzinfo=None))
                payload["moon_phase"] = phase["phase_name"]
                payload["moon_phase_key"] = phase["phase_key"]
                payload["moon_illumination"] = f"{phase['illumination']}%"
                payload["moon_age"] = f"{phase['age_days']:.1f}"
            except Exception:
                logger.debug("Sem fase da Lua nas efemérides de %s.", target_name)
        else:
            # Posição da Lua no mesmo instantâneo (avaliação de contaminação do
            # céu): degradação graciosa — sem kernel DE440 ou em falha de
            # cálculo, os campos são omitidos e o cliente mostra apenas o alvo.
            # Inclui o nascer/pôr da Lua nas 24 h seguintes: cada extremidade
            # pode faltar (ex.: Lua circumpolar) e é omitida.
            try:
                moon = planets["moon"]
                moon_observer = earth + topos
                moon_alt_deg, moon_az_deg = moon_altaz(moon, moon_observer, t)
                payload["moon_alt"] = f"{moon_alt_deg:.2f}°"
                payload["moon_az"] = f"{moon_az_deg:.2f}°"
                user_tz = get_user_timezone(current_user)
                moon_rise, moon_set = moon_rise_set(moon, moon_observer, t, t + timedelta(hours=24))
                if moon_rise is not None:
                    payload["moon_rise"] = format_hm_local(moon_rise, user_tz)
                if moon_set is not None:
                    payload["moon_set"] = format_hm_local(moon_set, user_tz)
            except Exception:
                logger.debug("Sem posição da Lua nas efemérides de %s.", target_name)

        # Estado do céu no instante calculado (altitude do Sol): diz se é dia,
        # crepúsculo civil/náutico/astronómico ou noite astronómica — contexto
        # essencial quando se calcula um alvo num horário qualquer ("é dia?"
        # responde-se à pergunta antes de se planear a sessão). Só faz sentido
        # com observador topocêntrico (satélites ficam de fora, tal como a
        # culminação). Degradação graciosa: sem kernel DE440 ou em falha de
        # cálculo os campos são omitidos e o cliente não mostra as linhas.
        if observer is not None:
            try:
                sun_alt_deg = float(altitude_of(planets["sun"], observer, t))
                sky_label, sky_key = twilight_state(sun_alt_deg)
                payload["sky_alt"] = f"{sun_alt_deg:.1f}°"
                payload["sky_label"] = sky_label
                payload["sky_key"] = sky_key
            except Exception:
                logger.debug("Sem estado do céu nas efemérides de %s.", target_name)
        return jsonify(payload)
    except EphemerisDataUnavailable as exc:
        # Mensagem dinâmica do kernel (mantida em PT por desenho); o cliente
        # mostra o aviso genérico "sem efemérides" quando não há error_key.
        return jsonify({"status": "error", "message": str(exc)}), 503
    except ValueError:
        return jsonify(
            {
                "status": "error",
                "message": "Formato de data inválido. Use AAAA-MM-DD.",
                "error_key": "eph_invalid_date",
            }
        ), 400
    except Exception:
        logger.exception("Erro ao calcular efemérides para %s", target_name)
        return jsonify(
            {
                "status": "error",
                "message": "Erro interno ao calcular efemérides.",
                "error_key": "eph_internal_error",
            }
        ), 500


@ephemeris_bp.route("/calculate_iss", methods=["POST"])
@login_required
def calculate_iss():
    """Calcula a distância 3D instantânea da ISS em relação a um corpo celeste."""
    data = request.get_json(silent=True) or {}
    target_name = str(data.get("target", "")).lower().strip()

    planet_key = PLANET_KEYS.get(target_name)
    iss = get_iss()
    if not iss or planet_key is None:
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "ISS ou objeto não encontrado.",
                    "error_key": "eph_iss_not_found",
                }
            ),
            400,
        )

    try:
        t = ts.now()
        body = planets[planet_key]
        distance = calculate_iss_distance_au(iss, body, t, earth)
        return jsonify({"status": "success", "distance_au": f"{distance:.4f}"})
    except EphemerisDataUnavailable as exc:
        return jsonify({"status": "error", "message": str(exc)}), 503
    except Exception:
        logger.exception("Erro ao calcular distância ISS-%s", target_name)
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "Erro interno ao calcular distância da ISS.",
                    "error_key": "eph_iss_internal_error",
                }
            ),
            500,
        )


@ephemeris_bp.route("/calculate_satellite", methods=["POST"])
@login_required
def calculate_satellite():
    """Calcula a distância 3D instantânea de um satélite em relação a um corpo celeste.

    Aceita ``satellite`` (nome no grupo stations da Celestrak; predefinição: a
    ISS) e ``target`` (corpo celeste suportado pelo kernel DE440).
    """
    data = request.get_json(silent=True) or {}
    satellite_name = str(data.get("satellite") or ISS_NAME).strip()
    target_name = str(data.get("target", "")).lower().strip()

    planet_key = PLANET_KEYS.get(target_name)
    satellite = get_satellite(satellite_name)
    if not satellite or planet_key is None:
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "Satélite ou objeto não encontrado.",
                    "error_key": "eph_satellite_not_found",
                }
            ),
            400,
        )

    try:
        t = ts.now()
        body = planets[planet_key]
        distance = calculate_iss_distance_au(satellite, body, t, earth)
        return jsonify({"status": "success", "distance_au": f"{distance:.4f}"})
    except EphemerisDataUnavailable as exc:
        return jsonify({"status": "error", "message": str(exc)}), 503
    except Exception:
        logger.exception("Erro ao calcular distância %s-%s", satellite_name, target_name)
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "Erro interno ao calcular distância do satélite.",
                    "error_key": "eph_satellite_internal_error",
                }
            ),
            500,
        )


# Direcções cardeais/intercardeais para o azimute das passagens (±22,5° cada).
# As chaves são constantes Python: a guarda de chaves mortas de i18n recolhe
# todas as constantes string (mesmo padrão de PLATE_SOLVE_STATUS_KEYS).
_AZIMUTH_LABELS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
AZIMUTH_DIRECTION_KEYS: dict[str, str] = {
    "N": "sat_dir_n",
    "NE": "sat_dir_ne",
    "E": "sat_dir_e",
    "SE": "sat_dir_se",
    "S": "sat_dir_s",
    "SW": "sat_dir_sw",
    "W": "sat_dir_w",
    "NW": "sat_dir_nw",
}


def _azimuth_direction_key(azimuth_deg: float) -> str:
    """Chave i18n da direcção cardeal correspondente a um azimute (graus)."""
    index = int(((azimuth_deg + 22.5) % 360.0) // 45.0) % 8
    return AZIMUTH_DIRECTION_KEYS[_AZIMUTH_LABELS[index]]


@ephemeris_bp.route("/passes", methods=["POST"])
@login_required
def calculate_passes():
    """Calcula as próximas passagens de um satélite acima do limiar de altitude.

    Aceita ``satellite`` (nome no grupo stations da Celestrak; predefinição: a
    ISS), ``hours`` (janela de previsão, 1–48 h, predefinição 24) e
    ``min_altitude`` (limiar em graus, 0–80, predefinição 10). As coordenadas
    vêm do pedido (``lat``/``lon``/``elevation``) ou da localização padrão do
    utilizador. Os instantes são formatados ``DD/MM HH:MM`` no fuso da
    localização; a duração usa o formatador neutro em idioma.
    """
    data = request.get_json(silent=True) or {}
    satellite_name = str(data.get("satellite") or ISS_NAME).strip()
    satellite = get_satellite(satellite_name)
    if not satellite:
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "Satélite não encontrado.",
                    "error_key": "eph_satellite_not_found",
                }
            ),
            400,
        )

    loc = LocationService.get_current_location()
    try:
        lat, lon, elev = _get_request_coordinates(data, loc)
    except ValueError as exc:
        # Mensagens de validação de coordenadas mantêm-se em PT por desenho
        # (rótulos fornecidos pelo chamador, como nas restantes rotas).
        return jsonify({"status": "error", "message": str(exc)}), 400

    # Janela de previsão limitada: 1–48 h (a varredura vectorizada de 48 h a
    # 1 minuto custa ~120 ms, barato no Raspberry Pi).
    try:
        hours = int(data.get("hours", 24))
    except (TypeError, ValueError):
        hours = 24
    hours = max(1, min(hours, 48))

    # Limiar de altitude: 0–80° (acima de 80° só passagens quase verticais).
    try:
        min_altitude = float(data.get("min_altitude", PASS_MIN_ALTITUDE_DEGREES))
    except (TypeError, ValueError):
        min_altitude = PASS_MIN_ALTITUDE_DEGREES
    min_altitude = max(0.0, min(min_altitude, 80.0))

    user_tz = get_user_timezone(current_user)
    # Cache persistente de curta duração: a janela de previsão é ancorada num
    # bucket de 5 minutos para evitar recalcular ~80 ms a cada pedido do mesmo
    # utilizador/localização/satélite.
    now = datetime.now(UTC)
    bucket = now.replace(minute=(now.minute // 5) * 5, second=0, microsecond=0)
    cache_key = (
        f"passes:{satellite_name}:{lat:.3f}:{lon:.3f}:{int(elev)}:"
        f"{hours}:{min_altitude:.1f}:{user_tz}:{bucket.isoformat()}"
    )
    try:
        cached = ExternalCacheService.get(cache_key)
    except Exception:
        logger.debug("Falha ao ler cache de passagens.", exc_info=True)
        cached = None
    if isinstance(cached, dict) and "passes" in cached:
        return jsonify(cached)

    # Vector topocêntrico directo (mesmo padrão do ramo satélite de
    # /ephemeris/calculate): satélite - local do observador.
    topos = wgs84.latlon(latitude_degrees=lat, longitude_degrees=lon, elevation_m=elev)
    observer = satellite - topos
    passes = find_passes(observer, now, hours=hours, min_altitude_degrees=min_altitude)

    payload_passes = []
    for item in passes:
        duration_seconds = (item["end"] - item["start"]).total_seconds()
        payload_passes.append(
            {
                "start": format_phase_when(item["start"], user_tz),
                "peak": format_phase_when(item["peak"], user_tz),
                "end": format_phase_when(item["end"], user_tz),
                "duration": format_exposure(duration_seconds),
                "max_altitude": f"{item['max_altitude']:.1f}°",
                "azimuth": f"{item['azimuth']:.0f}°",
                "az_key": _azimuth_direction_key(item["azimuth"]),
            }
        )
    payload = {"status": "success", "satellite": satellite.name, "passes": payload_passes}
    try:
        ExternalCacheService.set(cache_key, payload, ttl_seconds=300)
    except Exception:
        logger.debug("Falha ao guardar cache de passagens.", exc_info=True)
    return jsonify(payload)


@ephemeris_bp.route("/update_ephemeris", methods=["POST"])
@login_required
@admin_required
def update_ephemeris():
    """Atualiza ficheiros de efemérides, TLEs e dados orbitais de cometas.

    Restrito a administradores: sobrescreve ficheiros partilhados (kernel DE440,
    TLE e dados MPC) e consome largura de banda/disco significativos.
    """
    results: dict[str, bool] = {"ephem": False, "tle": False, "mpc": False}
    errors: dict[str, str] = {}

    try:
        try:
            update_de440_kernel(loader)
            for method_name in ("download_delta_t", "download_iers"):
                method = getattr(loader, method_name, None)
                if callable(method):
                    try:
                        method()
                    except Exception as exc:
                        logger.warning("Falha ao descarregar %s: %s", method_name, exc)
            results["ephem"] = True
        except Exception as exc:
            errors["ephem"] = str(exc)
            logger.warning("Falha ao atualizar o kernel de efemérides: %s", exc)

        try:
            loader.download(
                "https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle",
                filename="stations.txt",
            )
            results["tle"] = True
        except Exception as exc:
            errors["tle"] = str(exc)
            logger.warning("Falha ao atualizar TLEs: %s", exc)

        try:
            results["mpc"] = bool(update_mpc_data())
            if not results["mpc"]:
                errors["mpc"] = "Não foi possível descarregar os dados de cometas do MPC."
        except Exception as exc:
            errors["mpc"] = str(exc)
            logger.warning("Falha ao atualizar dados do MPC: %s", exc)

        updated = [name for name, ok in results.items() if ok]
        message = (
            "Atualização concluída: " + ", ".join(updated) + "."
            if updated
            else "Não foi possível atualizar nenhum conjunto de dados."
        )
        return jsonify(
            {"status": "success", "results": results, "errors": errors, "message": message}
        )
    except Exception:
        logger.exception("Erro inesperado ao atualizar efemérides")
        return jsonify({"status": "error", "message": "Erro interno ao atualizar efemérides."}), 500
