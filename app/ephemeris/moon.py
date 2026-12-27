# SPDX-License-Identifier: GPL-2.0-only
"""Ciclo lunar partilhado: fase, iluminação e idade da Lua.

Fonte única da tabela de fases lunares (limite de idade, nome PT e chave
i18n), consumida pelo painel "Esta Noite" (``app/tonight/service.py``) e
pela página de detalhes do diário de observações. A idade lunar é derivada
do epoch de lua nova conhecido e do mês sinódico; a iluminação segue a
relação clássica ``fração = (1 - cos(elongação)) / 2`` com a elongação
aproximada pelo ciclo sinódico — suficiente para registo de observações e
sem exigir o kernel DE440.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

# Epoch de lua nova conhecida (JD TT): 2000-01-06 18:14 UTC.
NEW_MOON_EPOCH_JD = 2451550.26
# Duração do ciclo sinódico em dias.
SYNODIC_MONTH_DAYS = 29.530588853

# Tabela única das fases lunares: (idade máxima em dias, nome PT, chave i18n).
# Fonte única para ``moon_phase_name`` e ``moon_phase_key`` — evita duplicar
# os limites do ciclo sinódico em dois sítios.
MOON_PHASES: tuple[tuple[float, str, str], ...] = (
    (1.85, "Lua Nova", "moon_phase_new"),
    (5.54, "Crescente Côncava", "moon_phase_waxing_concave"),
    (9.23, "Quarto Crescente", "moon_phase_first_quarter"),
    (12.92, "Gibosa Crescente", "moon_phase_waxing_gibbous"),
    (16.61, "Lua Cheia", "moon_phase_full"),
    (20.30, "Gibosa Minguante", "moon_phase_waning_gibbous"),
    (23.99, "Quarto Minguante", "moon_phase_last_quarter"),
    (27.68, "Minguante Côncava", "moon_phase_waning_concave"),
)


def moon_phase_name(age_days: float) -> str:
    """Nome da fase lunar a partir da idade em dias (ciclo sinódico)."""
    for limit, name, _key in MOON_PHASES:
        if age_days < limit:
            return name
    return MOON_PHASES[0][1]  # fim do ciclo → recomeça em Lua Nova


def moon_phase_key(age_days: float) -> str:
    """Chave i18n da fase lunar (mesma tabela que ``moon_phase_name``)."""
    for limit, _name, key in MOON_PHASES:
        if age_days < limit:
            return key
    return MOON_PHASES[0][2]


def moon_age_days(moment: datetime) -> float:
    """Idade lunar (dias desde a lua nova) para um instantâneo UTC naive.

    Usa a escala de tempo Skyfield (apenas os segundos bisextos embebidos,
    sem o kernel DE440) para converter o instantâneo em JD TT.
    """
    from app.ephemeris.service import get_ts

    t = get_ts().utc(
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second + moment.microsecond / 1_000_000,
    )
    return (float(t.tt) - NEW_MOON_EPOCH_JD) % SYNODIC_MONTH_DAYS


def moon_illumination(age_days: float) -> float:
    """Fração iluminada da Lua (0–1) a partir da idade no ciclo sinódico.

    Elongação aproximada: ``2π · idade / mês sinódico`` (0 na lua nova,
    π na lua cheia); a fração iluminada é ``(1 - cos(elongação)) / 2``.
    """
    elongation = 2 * math.pi * (age_days % SYNODIC_MONTH_DAYS) / SYNODIC_MONTH_DAYS
    return (1 - math.cos(elongation)) / 2


# Fases principais do ciclo lunar: pontos exactos dos quartos do mês
# sinódico (lua nova, quarto crescente, lua cheia, quarto minguante). São
# as datas que o astrónomo consulta para planear sessões de céu profundo
# longe da Lua cheia — distintas dos limites de nomeação de ``MOON_PHASES``.
MOON_PRINCIPAL_PHASES: tuple[tuple[float, str, str], ...] = (
    (0.0, "Lua Nova", "moon_phase_new"),
    (SYNODIC_MONTH_DAYS / 4, "Quarto Crescente", "moon_phase_first_quarter"),
    (SYNODIC_MONTH_DAYS / 2, "Lua Cheia", "moon_phase_full"),
    (3 * SYNODIC_MONTH_DAYS / 4, "Quarto Minguante", "moon_phase_last_quarter"),
)


def next_moon_phases(moment: datetime, limit: int = 4) -> list[dict]:
    """Próximas fases principais da Lua a partir de um instantâneo UTC naive.

    As fases situam-se nos quartos exactos do mês sinódico; a data de cada
    uma deriva da idade lunar corrente, sem exigir o kernel DE440. Devolve
    até ``limit`` dicts ordenados por proximidade, com ``phase_name`` (PT,
    fallback visível), ``phase_key`` (chave i18n traduzível no cliente),
    ``moment`` (UTC naive) e ``days_ahead`` (dias até à fase, arredondado
    a uma casa decimal).
    """
    age = moon_age_days(moment)
    phases = []
    for target_age, name, key in MOON_PRINCIPAL_PHASES:
        delta_days = (target_age - age) % SYNODIC_MONTH_DAYS
        phases.append(
            {
                "phase_name": name,
                "phase_key": key,
                "moment": moment + timedelta(days=delta_days),
                "days_ahead": round(delta_days, 1),
            }
        )
    phases.sort(key=lambda p: p["days_ahead"])
    return phases[:limit]


def moon_phase_at(moment: datetime) -> dict:
    """Fase completa da Lua para um instantâneo UTC naive.

    Devolve ``phase_name`` (PT, fallback visível), ``phase_key`` (chave i18n
    traduzível no cliente), ``illumination`` (percentagem arredondada) e
    ``age_days`` (idade lunar arredondada a uma casa decimal).
    """
    age = moon_age_days(moment)
    return {
        "phase_name": moon_phase_name(age),
        "phase_key": moon_phase_key(age),
        "illumination": round(moon_illumination(age) * 100),
        "age_days": round(age, 1),
    }


def moon_altaz(moon, observer, moment) -> tuple[float, float]:
    """Altitude e azimute (graus) da Lua para o observador num instantâneo.

    ``moment`` pode ser ``Time`` de Skyfield ou datetime; o corpo ``moon`` é
    fornecido pelo chamador (ex.: ``planets["moon"]``) para o módulo não
    depender do carregamento do kernel.
    """
    alt, az, _ = observer.at(moment).observe(moon).apparent().altaz()
    return float(alt.degrees), float(az.degrees)


def moon_altaz_at(
    moment: datetime, latitude: float, longitude: float, elevation_m: float = 0.0
) -> tuple[float, float] | None:
    """Altitude e azimute da Lua para um instantâneo UTC naive e localização.

    Partilhado pelos detalhes do diário e da galeria (avaliação de
    contaminação céu pela Lua no instante observado/captado). Exige o
    kernel DE440: se estiver indisponível ou o cálculo falhar, devolve
    ``None`` para o chamador omitir as linhas sem rebentar a página
    (degradação graciosa). O import de ``app.ephemeris.service`` é lazy
    para este módulo continuar independente do carregamento do kernel.
    """
    try:
        from skyfield.api import wgs84

        from app.ephemeris import service

        observer = service.earth + wgs84.latlon(
            latitude_degrees=latitude,
            longitude_degrees=longitude,
            elevation_m=elevation_m,
        )
        t = service.ts.utc(
            moment.year,
            moment.month,
            moment.day,
            moment.hour,
            moment.minute,
        )
        return moon_altaz(service.planets["moon"], observer, t)
    except Exception:
        logger.debug("Posição da Lua indisponível (sem kernel DE440 ou falha de cálculo).")
        return None


def moon_rise_set_at(moment: datetime, latitude: float, longitude: float, hours: int = 24) -> tuple:
    """Primeiro nascer e pôr da Lua na janela ``[moment, moment + hours]``.

    Recebe um instantâneo UTC naive e uma localização (graus); devolve
    ``(rise, moon_set)`` com objectos ``Time`` de Skyfield (ou ``None``
    quando não há cruzamento). Exige o kernel DE440: em indisponibilidade
    ou falha de cálculo devolve ``(None, None)`` para o chamador degradar
    graciosamente (o planeador usa o mesmo padrão). O import de
    ``app.ephemeris.service`` é lazy para este módulo não depender do
    carregamento do kernel.
    """
    try:
        from datetime import timedelta

        from skyfield.api import wgs84

        from app.ephemeris import service

        observer = service.earth + wgs84.latlon(
            latitude_degrees=latitude,
            longitude_degrees=longitude,
        )
        t_start = service.ts.utc(
            moment.year,
            moment.month,
            moment.day,
            moment.hour,
            moment.minute,
        )
        moon = service.planets["moon"]
        return moon_rise_set(moon, observer, t_start, t_start + timedelta(hours=hours))
    except Exception:
        logger.debug("Nascer/pôr da Lua indisponível (sem kernel DE440 ou falha).")
        return None, None


def moon_rise_set(moon, observer, t_start, t_end) -> tuple:
    """Primeiro nascer e pôr da Lua na janela ``[t_start, t_end]`` (``Time``).

    Usa ``find_discrete`` do Skyfield com uma indicadora vectorizada de
    altitude > 0°. Devolve ``(rise, set)`` com ``None`` quando não há
    cruzamento no intervalo (falhas também degradam para ``(None, None)``).
    """
    from skyfield.searchlib import find_discrete

    def moon_alt(t):
        return observer.at(t).observe(moon).apparent().altaz()[0].degrees

    class _Indicator:
        step_days = 2.0 / 1440.0  # passo de amostragem de 2 minutos

        def __call__(self, t):
            return moon_alt(t) > 0.0

    try:
        times, which = find_discrete(t_start, t_end, _Indicator())
    except Exception:
        logger.warning("Falha ao procurar nascer/pôr da Lua.", exc_info=True)
        return None, None
    pairs = list(zip(list(times), [bool(w) for w in which], strict=True))
    ups = [t for t, up in pairs if up]
    downs = [t for t, up in pairs if not up]
    return (ups[0] if ups else None, downs[0] if downs else None)
