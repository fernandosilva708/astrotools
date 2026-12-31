# SPDX-License-Identifier: GPL-2.0-only
import logging
from datetime import UTC, datetime, timedelta

from flask import Blueprint, jsonify, render_template, request
from flask_login import login_required
from skyfield.api import Star, wgs84

from app.catalog import planner_catalog
from app.ephemeris.airmass import airmass
from app.ephemeris.catalog_plan import (
    catalog_altitudes,
    catalog_object_windows,
    catalog_transits,
)
from app.ephemeris.moon import moon_altaz, moon_phase_at, moon_rise_set, next_moon_phases
from app.ephemeris.planet_plan import (
    planet_object_windows,
    planet_positions,
    planet_transits,
    resolve_planner_planet,
)
from app.ephemeris.service import PLANET_KEYS, EphemerisDataUnavailable, earth, planets, ts
from app.ephemeris.sun import solar_dark_window
from app.ephemeris.window import (
    best_moonless_window,
    dark_intervals,
    moonless_intervals_for,
)
from app.jobs import ExternalCacheService
from app.models import CelestialObject
from app.timezone_utils import format_hm_local, format_phase_when, get_zoneinfo, to_local_time
from app.utils import LocationService

planner_bp = Blueprint("planner", __name__)

logger = logging.getLogger(__name__)


def _fmt_hm(time_obj, local_tz) -> str:
    """Formata um ``Time`` de Skyfield (ou datetime) como ``HH:MM`` local.

    Delegação no formatador partilhado ``format_hm_local``
    (``app.timezone_utils``) — o mesmo é usado pelos detalhes do diário e
    da galeria (nascer/pôr da Lua).
    """
    return format_hm_local(time_obj, local_tz)


def _location_timezone(loc):
    """Obtém o fuso IANA da localização atual com recurso seguro a Lisboa."""
    return get_zoneinfo(getattr(loc, "timezone", None))


def _parse_search_datetime(args, local_tz):
    """Interpreta os parâmetros GET ``data``/``hora`` no fuso da localização.

    Partilhado entre o índice (lista de objetos) e o endpoint do gráfico,
    para que a janela horária do gráfico comece no instante pesquisado (e não
    sempre em "agora"). Devolve ``(search_dt, search_date, search_hora)``:
    ``search_dt`` é ``None`` quando a pesquisa está em falta ou é inválida
    (o chamador decide o fallback).
    """
    search_date = (args.get("data") or "").strip()
    search_hora = (args.get("hora") or "").strip()
    if not (search_date and search_hora):
        return None, search_date, search_hora
    try:
        naive = datetime.strptime(f"{search_date} {search_hora}", "%Y-%m-%d %H:%M")
        return naive.replace(tzinfo=local_tz).astimezone(UTC), search_date, search_hora
    except ValueError:
        return None, search_date, search_hora


@planner_bp.route("/")
@login_required
def index():
    """Planeia a sessão de observação sugerindo objetos visíveis no céu local.

    Aceita uma pesquisa opcional por data e hora (parâmetros GET ``data`` e
    ``hora``); sem pesquisa, usa o instante atual.
    """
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

    # Pesquisa por data/hora: interpreta os valores no fuso da localização.
    search_dt, search_date, search_hora = _parse_search_datetime(request.args, local_tz)

    when_utc = search_dt or datetime.now(UTC)

    # Tenta carregar objetos celestes da base de dados; sem registos, usa o
    # catálogo estático completo (110 Messier + Polaris). Em ambos os casos as
    # efemérides são calculadas em lote (uma avaliação empilhada por instante
    # para todo o catálogo) — essencial para 111 objetos no Raspberry Pi.
    catalog_objs = CelestialObject.query.all()
    if not catalog_objs:
        db_catalog = planner_catalog()
    else:
        db_catalog = [{"name": obj.name, "ra": obj.ra, "dec": obj.dec} for obj in catalog_objs]

    visible_objects = []
    observer = None
    moment = None
    try:
        observer = earth + wgs84.latlon(latitude_degrees=lat, longitude_degrees=lon)
        moment = ts.utc(
            when_utc.year,
            when_utc.month,
            when_utc.day,
            when_utc.hour,
            when_utc.minute,
        )

        # Intervalos escuros e sem Lua calculados uma única vez e partilhados
        # pelos cartões de objeto (poupa cruzamentos por objeto). ``None``
        # marca indisponibilidade (sem kernel); lista vazia é "calculado, mas
        # sem janela" — distinção que evita recalcular por objeto em falha.
        obj_darks = None
        obj_moonless = None
        try:
            t24 = moment + timedelta(hours=24)
            obj_darks = dark_intervals(observer, moment, t24)
            obj_moonless = moonless_intervals_for(observer, moment, t24)
        except Exception:
            logger.warning("Falha ao calcular as janelas partilhadas no planeador.", exc_info=True)

        # Altitude/azimute de todo o catálogo no instante pesquisado numa
        # única avaliação empilhada (o custo de 111 estrelas ≈ o de uma).
        alts, azs = catalog_altitudes(observer, db_catalog, moment)
        if alts is not None and azs is not None:
            visible_idx: list[int] = []
            for i, obj in enumerate(db_catalog):
                alt_deg = float(alts[i])
                entry = {
                    "name": obj["name"],
                    "altitude": f"{alt_deg:.1f}°",
                    "azimuth": f"{float(azs[i]):.1f}°",
                    "visible": alt_deg > 10,
                    "alt_deg": alt_deg,
                    # Coordenadas para o botão "Registar" pré-preencher o diário.
                    # O catálogo guarda RA em horas; o diário usa graus decimais.
                    "ra_deg": float(obj["ra"]) * 15.0,
                    "dec": obj["dec"],
                }
                visible_objects.append(entry)
                if entry["visible"]:
                    visible_idx.append(i)

            visible_catalog = [db_catalog[i] for i in visible_idx]

            # Culminação nas 24 h seguintes para os objetos visíveis: o melhor
            # instante da sessão. Amostragem grosseira (30 min) e refinação
            # fina (5 min) vectorizadas para o conjunto de visíveis; em falha
            # ou com instantes simulados o campo é omitido (degradação
            # graciosa).
            if visible_catalog:
                transits = catalog_transits(
                    observer,
                    visible_catalog,
                    moment,
                    coarse_step_minutes=30,
                    fine_step_minutes=5,
                )
                if transits is not None:
                    for k, i in enumerate(visible_idx):
                        transit_time = transits[k] if k < len(transits) else None
                        if transit_time is not None:
                            visible_objects[i]["transit"] = _fmt_hm(transit_time, local_tz)

            # Melhor janela do objeto: acima de 30°, céu escuro e sem Lua nas
            # 24 h seguintes (intervalos partilhados acima). Exige os dois
            # intervalos (sem kernel da Lua não há como saber "sem Lua"); o
            # cálculo é vectorizado para o conjunto de visíveis.
            if visible_catalog and obj_darks is not None and obj_moonless is not None:
                windows = catalog_object_windows(
                    observer,
                    visible_catalog,
                    moment,
                    moment + timedelta(hours=24),
                    darks=obj_darks,
                    moonless=obj_moonless,
                )
                if windows is not None:
                    for k, i in enumerate(visible_idx):
                        ow = windows[k] if k < len(windows) else None
                        if ow is not None and ow["start"] is not None:
                            visible_objects[i]["object_window"] = {
                                "start": _fmt_hm(ow["start"], local_tz),
                                "end": _fmt_hm(ow["end"], local_tz),
                                "hours": ow["hours"],
                            }

        # Planetas do sistema solar: movem-se (não podem ser empilhados como
        # estrelas fixas), mas o Skyfield vectoriza um vector de instantes por
        # planeta — os 7 custam poucos milissegundos. Entram na mesma lista de
        # cartões (ordenados por altitude com o catálogo Messier), com a
        # culminação e a janela tripla calculadas sobre os mesmos intervalos
        # escuros/sem Lua partilhados pela página.
        planet_list = planet_positions(observer, moment)
        if planet_list is not None:
            planet_entries = []
            for p in planet_list:
                alt_deg = p["alt_deg"]
                entry = {
                    "name": p["name"],
                    "altitude": f"{alt_deg:.1f}°",
                    "azimuth": f"{p['az_deg']:.1f}°",
                    "visible": alt_deg > 10,
                    "alt_deg": alt_deg,
                    "ra_deg": p["ra_deg"],
                    "dec": p["dec"],
                }
                visible_objects.append(entry)
                if entry["visible"]:
                    planet_entries.append(entry)

            if planet_entries:
                p_transits = planet_transits(
                    observer, moment, coarse_step_minutes=30, fine_step_minutes=5
                )
                if p_transits is not None:
                    for entry in planet_entries:
                        transit_time = p_transits.get(entry["name"])
                        if transit_time is not None:
                            entry["transit"] = _fmt_hm(transit_time, local_tz)
                if obj_darks is not None and obj_moonless is not None:
                    p_windows = planet_object_windows(
                        observer,
                        moment,
                        moment + timedelta(hours=24),
                        darks=obj_darks,
                        moonless=obj_moonless,
                    )
                    if p_windows is not None:
                        for entry in planet_entries:
                            ow = p_windows.get(entry["name"])
                            if ow is not None and ow["start"] is not None:
                                entry["object_window"] = {
                                    "start": _fmt_hm(ow["start"], local_tz),
                                    "end": _fmt_hm(ow["end"], local_tz),
                                    "hours": ow["hours"],
                                }
    except EphemerisDataUnavailable:
        visible_objects = []

    # Condições da Lua no instante pesquisado: fase/iluminação (ciclo lunar
    # partilhado) e posição/nascer/pôr (kernel DE440). Degradação graciosa —
    # sem efemérides ou em falha de cálculo, o cartão da Lua fica omitido.
    moon_info = None
    if observer is not None and moment is not None:
        try:
            moon = planets["moon"]
            moon_alt_deg, moon_az_deg = moon_altaz(moon, observer, moment)
            rise, moon_set = moon_rise_set(moon, observer, moment, moment + timedelta(hours=24))
            moon_info = {
                **moon_phase_at(when_utc.replace(tzinfo=None)),
                "altitude": f"{moon_alt_deg:.1f}°",
                "azimuth": f"{moon_az_deg:.1f}°",
                "up": moon_alt_deg > 0,
                "rise": _fmt_hm(rise, local_tz),
                "set": _fmt_hm(moon_set, local_tz),
            }
        except Exception:
            logger.warning("Falha ao calcular as condições da Lua no planeador.", exc_info=True)

    # Janela escura astronómica (Sol < −18°) a partir do instante pesquisado:
    # partilhada com o painel "Esta Noite" (app.ephemeris.sun). Degradação
    # graciosa — em falha de cálculo, o cartão fica omitido.
    dark_window = None
    if observer is not None:
        try:
            dark = solar_dark_window(observer, when_utc)
            dark_window = {
                "start": _fmt_hm(dark["start"], local_tz),
                "end": _fmt_hm(dark["end"], local_tz),
                "hours": dark["hours"],
            }
        except Exception:
            logger.warning("Falha ao calcular a janela escura no planeador.", exc_info=True)

    # Melhor janela sem Lua: intersecção da escuridão astronómica com os
    # instantes em que a Lua está abaixo do horizonte — o melhor trecho
    # contínuo para observação de céu profundo sem contaminação lunar.
    # Degradação graciosa: em falha de cálculo, o cartão é omitido.
    moonless_window = None
    if observer is not None:
        mw = best_moonless_window(observer, when_utc)
        if mw is not None:
            moonless_window = {
                "start": _fmt_hm(mw["start"], local_tz),
                "end": _fmt_hm(mw["end"], local_tz),
                "hours": mw["hours"],
            }

    # Calendário lunar: próximas fases principais a partir do instante
    # pesquisado (módulo partilhado app.ephemeris.moon, sem kernel DE440 —
    # aparece mesmo quando o cartão da Lua é omitido). Degradação graciosa.
    moon_calendar = None
    try:
        moon_calendar = [
            {
                "phase_name": p["phase_name"],
                "phase_key": p["phase_key"],
                "when": format_phase_when(p["moment"], local_tz),
            }
            for p in next_moon_phases(when_utc.replace(tzinfo=None))
        ]
    except Exception:
        logger.warning("Falha ao calcular o calendário lunar no planeador.", exc_info=True)

    visible_objects.sort(key=lambda x: x["alt_deg"], reverse=True)
    when_local = to_local_time(when_utc, local_tz)
    return render_template(
        "planner/index.html",
        objects=visible_objects,
        moon_info=moon_info,
        moon_calendar=moon_calendar,
        dark_window=dark_window,
        moonless_window=moonless_window,
        now=when_local.strftime("%Y-%m-%d %H:%M") if when_local else "—",
        is_search=search_dt is not None,
        search_date=search_date,
        search_hora=search_hora,
    )


@planner_bp.route("/chart/<object_name>")
@login_required
def get_chart_data(object_name):
    """Gera pontos de altitude horária para 12 horas a partir do instante pedido.

    Sem parâmetros de pesquisa, usa o instante atual; com ``data``/``hora``
    (os mesmos do formulário de pesquisa do índice), a janela começa nesse
    instante — coerente com a lista de objetos, que mostra altitudes no
    instante pesquisado.
    """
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

    # Instante de partida: pesquisa por data/hora (se válida) ou "agora".
    search_dt, _, _ = _parse_search_datetime(request.args, local_tz)
    start_time = search_dt or datetime.now(UTC)

    # Cache persistente de curta duração para o gráfico (13 avaliações do alvo
    # + 13 da Lua): buckets de 5 min quando "agora", minuto exacto na pesquisa.
    if search_dt is None:
        bucket = start_time.replace(minute=(start_time.minute // 5) * 5, second=0, microsecond=0)
    else:
        bucket = start_time.replace(second=0, microsecond=0)
    cache_key = (
        f"chart:{object_name.lower()}:{lat:.3f}:{lon:.3f}:"
        f"{getattr(local_tz, 'key', str(local_tz))}:{bucket.isoformat()}"
    )
    try:
        cached = ExternalCacheService.get(cache_key)
    except Exception:
        logger.debug("Falha ao ler cache do gráfico do planeador.", exc_info=True)
        cached = None
    if isinstance(cached, dict) and "altitudes" in cached:
        return jsonify(cached)

    # Procura primeiro na base de dados
    db_obj = CelestialObject.query.filter(CelestialObject.name.ilike(object_name)).first()
    target_body = None
    if db_obj:
        ra_val = db_obj.ra
        dec_val = db_obj.dec
    else:
        # Fallback para o catálogo estático (110 Messier + Polaris)
        obj_data = next(
            (
                item
                for item in planner_catalog()
                if str(item.get("name", "")).lower() == object_name.lower()
            ),
            None,
        )
        if obj_data:
            ra_val = obj_data["ra"]
            dec_val = obj_data["dec"]
        else:
            # Planetas do planeador: resolução restrita aos 7 planetas (nunca
            # toca no catálogo MPC). O corpo é obtido pelo mesmo recurso
            # ``planets`` da rota (degradação controlada sem kernel DE440).
            planet_key = resolve_planner_planet(object_name)
            if planet_key is None:
                # error_key permite ao cliente (planner.js) traduzir o erro.
                return {
                    "error": "Objeto não encontrado",
                    "error_key": "planner_object_not_found",
                }, 404
            try:
                target_body = planets[PLANET_KEYS[planet_key]]
            except EphemerisDataUnavailable as exc:
                return jsonify({"error": str(exc)}), 503
            ra_val = dec_val = 0.0

    target = target_body if target_body is not None else Star(ra_hours=ra_val, dec_degrees=dec_val)
    labels, altitudes, airmasses = [], [], []

    try:
        observer = earth + wgs84.latlon(latitude_degrees=lat, longitude_degrees=lon)
        # Série opcional da Lua: permite ver quando ela está acima do
        # horizonte durante a janela do alvo (contaminação céu). Sem kernel
        # DE440 ou em falha, o gráfico é devolvido apenas com o alvo.
        moon = None
        try:
            moon = planets["moon"]
        except EphemerisDataUnavailable:
            moon = None
        moon_altitudes = [] if moon is not None else None
        for i in range(13):
            future_time = start_time + timedelta(hours=i)
            t = ts.utc(
                future_time.year,
                future_time.month,
                future_time.day,
                future_time.hour,
                future_time.minute,
            )
            alt, _, _ = observer.at(t).observe(target).apparent().altaz()

            local_future = to_local_time(future_time, local_tz)
            labels.append(local_future.strftime("%H:%M") if local_future else "—")
            altitudes.append(round(max(0, alt.degrees), 1))
            # Masa de aire no mesmo instante (função pura da altitude — sem
            # custo adicional de cálculo): qualidade óptica ao longo da
            # noite. Abaixo do horizonte é ``None`` (JSON null) — sem
            # significado físico, o Chart.js desenha um intervalo em falta.
            air = airmass(alt.degrees)
            airmasses.append(round(air, 2) if air is not None else None)

            if moon is not None and moon_altitudes is not None:
                try:
                    moon_alt, _moon_az = moon_altaz(moon, observer, t)
                    moon_altitudes.append(round(max(0.0, moon_alt), 1))
                except Exception:
                    logger.warning("Falha ao calcular a altitude da Lua no gráfico.", exc_info=True)
                    moon_altitudes = None
    except EphemerisDataUnavailable as exc:
        return jsonify({"error": str(exc)}), 503

    payload = {"labels": labels, "altitudes": altitudes, "object": object_name}
    if airmasses:
        payload["airmasses"] = airmasses
    if moon_altitudes is not None:
        payload["moon_altitudes"] = moon_altitudes
    try:
        ExternalCacheService.set(cache_key, payload, ttl_seconds=300)
    except Exception:
        logger.debug("Falha ao guardar cache do gráfico do planeador.", exc_info=True)
    return payload
