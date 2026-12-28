# SPDX-License-Identifier: GPL-2.0-only
"""Planeamento dos planetas do sistema solar no planeador de sessão.

O catálogo Messier é estático e calculado em lote por pilha de ``Star``
(``app.ephemeris.catalog_plan``); os planetas movem-se e não podem ser
empilhados como estrelas fixas. Ainda assim o Skyfield aceita um vector de
instantes numa única avaliação (``observer.at(times).observe(body)``), pelo
que varrer 24 h a 10 minutos para os 7 planetas custa poucos milissegundos —
o planeamento segue o mesmo contrato do catálogo: altitude/azimute no
instante pesquisado, culminação (passos 30/5 min) e janela tripla "acima de
30° ∩ céu escuro ∩ sem Lua".

Em falha de cálculo as funções devolvem ``None`` — o chamador omite os
campos correspondentes (degradação graciosa), tal como no catálogo.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta

import numpy as np

from app.ephemeris.catalog_plan import _high_intervals_minutes
from app.ephemeris.service import PLANET_ALIASES, PLANET_KEYS, planets, ts
from app.ephemeris.sun import hours_between
from app.ephemeris.window import _longest_intersection

logger = logging.getLogger(__name__)

# Planetas do planeador: nome PT (igual ao das sugestões/aliases do resolver
# de efemérides) e chave de PLANET_KEYS. O Sol e a Lua ficam de fora: a Lua
# tem cartão próprio no planeador e o Sol não é alvo nocturno.
PLANNER_PLANETS: tuple[tuple[str, str], ...] = (
    ("Mercúrio", "mercury"),
    ("Vénus", "venus"),
    ("Marte", "mars"),
    ("Júpiter", "jupiter"),
    ("Saturno", "saturn"),
    ("Úrano", "uranus"),
    ("Neptuno", "neptune"),
)

_PLANET_SHORT_KEYS = frozenset(short for _name, short in PLANNER_PLANETS)

# Passo de amostragem da janela por objeto (minutos): o mesmo do catálogo.
_WINDOW_STEP_MINUTES = 10

# Limiar de altitude "bem alto" para a janela por objeto (graus): o mesmo do
# catálogo Messier.
_OBJECT_MIN_ALTITUDE_DEGREES = 30.0


def resolve_planner_planet(name: str) -> str | None:
    """Devolve a chave de ``PLANET_KEYS`` para um planeta do planeador.

    Aceita o nome PT dos cartões ("Marte", "Vénus") e as grafias inglesas do
    kernel ("mars", "venus"), sem nunca consultar o catálogo MPC (ao contrário
    de ``get_body_object``, que para nomes desconhecidos pode descarregar
    ~91 MB do MPCORB.DAT). Devolve ``None`` para qualquer outro nome —
    incluindo o Sol, a Lua e a Terra, que não são cartões do planeador.
    """
    clean = name.strip().lower()
    short = clean if clean in _PLANET_SHORT_KEYS else PLANET_ALIASES.get(clean)
    if short not in _PLANET_SHORT_KEYS:
        return None
    return short


def _start_datetime(t_start) -> datetime:
    """Converte o instante inicial (``Time`` ou ``datetime``) em datetime UTC."""
    if isinstance(t_start, datetime):
        return t_start
    if hasattr(t_start, "utc_datetime"):
        value = t_start.utc_datetime()
        if isinstance(value, datetime):
            return value
    raise TypeError("instante inicial não é um datetime real")


def _times_from_minutes(t_start, minutes: Sequence[int]):
    """Vector ``Time`` do Skyfield para os minutos dados a partir de ``t_start``."""
    start_dt = _start_datetime(t_start)
    moments = [start_dt + timedelta(minutes=m) for m in minutes]
    return ts.utc(
        [m.year for m in moments],
        [m.month for m in moments],
        [m.day for m in moments],
        [m.hour for m in moments],
        [m.minute for m in moments],
    )


def body_altitudes_over(observer, body, t_start, minutes: Sequence[int]) -> np.ndarray:
    """Altitudes (graus) do corpo nos minutos dados — uma avaliação vectorizada.

    Resultados escalares (observadores simulados nos testes) são distribuídos
    por todas as amostras, mantendo o contrato com os testes de rota.
    """
    times = _times_from_minutes(t_start, minutes)
    alt, _, _ = observer.at(times).observe(body).apparent().altaz()
    values = np.asarray(alt.degrees, dtype=float)
    if values.ndim == 0:
        values = np.full(len(minutes), float(values))
    return values


def planet_positions(observer, moment) -> list[dict] | None:
    """Posição (altitude, azimute, RA, Dec) dos planetas no instante dado.

    Devolve uma lista de dicts ``{"name", "alt_deg", "az_deg", "ra_deg",
    "dec"}`` na ordem de ``PLANNER_PLANETS`` ou ``None`` em falha de cálculo
    (degradação graciosa — os planetas ficam de fora dos cartões).
    """
    try:
        results: list[dict] = []
        for name, short_key in PLANNER_PLANETS:
            body = planets[PLANET_KEYS[short_key]]
            apparent = observer.at(moment).observe(body).apparent()
            alt, az, _ = apparent.altaz()
            ra, dec, _ = apparent.radec()
            results.append(
                {
                    "name": name,
                    "alt_deg": float(alt.degrees),
                    "az_deg": float(az.degrees),
                    "ra_deg": float(ra.hours) * 15.0,
                    "dec": float(dec.degrees),
                }
            )
        return results
    except Exception:
        logger.warning("Falha ao calcular as posições dos planetas no planeador.", exc_info=True)
        return None


def planet_transits(
    observer,
    t_start,
    hours: int = 24,
    coarse_step_minutes: int = 30,
    fine_step_minutes: int = 5,
) -> dict[str, datetime | None] | None:
    """Culminação de cada planeta na janela dada (contrato de ``find_transit``).

    Para cada planeta faz um varrimento grosseiro vectorizado e refina a
    vizinhança do pico numa única avaliação fina. Devolve um dict
    ``{nome: datetime UTC | None}`` ou ``None`` em falha global — o chamador
    omite os campos de culminação.
    """
    try:
        _start_datetime(t_start)
        total_minutes = hours * 60
        coarse_minutes = list(range(0, total_minutes + 1, coarse_step_minutes))
        results: dict[str, datetime | None] = {}
        for name, short_key in PLANNER_PLANETS:
            body = planets[PLANET_KEYS[short_key]]
            coarse = body_altitudes_over(observer, body, t_start, coarse_minutes)
            if len(coarse) != len(coarse_minutes):
                return None
            best_idx = int(np.argmax(coarse))
            peak_minute = coarse_minutes[best_idx]
            lo = max(0, peak_minute - coarse_step_minutes)
            hi = min(total_minutes, peak_minute + coarse_step_minutes)
            fine_minutes = list(range(lo, hi + 1, fine_step_minutes))
            fine = body_altitudes_over(observer, body, t_start, fine_minutes)
            best_alt = float(coarse[best_idx])
            best_minute = peak_minute
            for minute, alt in zip(fine_minutes, fine.tolist(), strict=True):
                if float(alt) > best_alt:
                    best_alt = float(alt)
                    best_minute = minute
            moment = t_start + timedelta(minutes=best_minute)
            if hasattr(moment, "utc_datetime"):
                moment = moment.utc_datetime()
            results[name] = moment if isinstance(moment, datetime) else None
        return results
    except Exception:
        logger.warning("Falha ao calcular as culminações dos planetas.", exc_info=True)
        return None


def planet_object_windows(
    observer,
    t_start,
    t_end,
    darks: list,
    moonless: list,
    min_altitude_deg: float = _OBJECT_MIN_ALTITUDE_DEGREES,
) -> dict[str, dict | None] | None:
    """Melhor janela contínua "alto ∩ escuro ∩ sem Lua" por planeta.

    Reproduz o contrato de ``catalog_object_windows`` para os planetas: a
    amostragem de altitude é vectorizada por planeta (uma avaliação para
    todos os instantes da janela) e a intersecção tripla usa os intervalos
    ``darks``/``moonless`` partilhados com os cartões do catálogo.
    Devolve ``{nome: {"start", "end", "hours"} | None}`` ou ``None`` em falha
    global — o chamador omite o campo.
    """
    try:
        if not darks:
            return None
        _start_datetime(t_start)
        delta = t_end - t_start
        if hasattr(delta, "total_seconds"):
            total_minutes = int(delta.total_seconds() // 60)
        else:
            total_minutes = int(float(delta) * 1440)
        step = _WINDOW_STEP_MINUTES
        minutes = list(range(0, total_minutes + 1, step))
        results: dict[str, dict | None] = {}
        for name, short_key in PLANNER_PLANETS:
            body = planets[PLANET_KEYS[short_key]]
            alts = body_altitudes_over(observer, body, t_start, minutes)
            if len(alts) != len(minutes):
                return None
            segments = _high_intervals_minutes(alts, total_minutes, step, min_altitude_deg)
            if not segments:
                results[name] = None
                continue
            high = [
                (t_start + timedelta(minutes=lo), t_start + timedelta(minutes=hi))
                for lo, hi in segments
            ]
            segs = []
            for h_start, h_end in high:
                for d_start, d_end in darks:
                    lo = max(h_start, d_start)
                    hi = min(h_end, d_end)
                    if hi > lo:
                        segs.append((lo, hi))
            best = _longest_intersection(segs, moonless)
            if best is None:
                results[name] = None
            else:
                results[name] = {
                    "start": best[0],
                    "end": best[1],
                    "hours": round(hours_between(best[0], best[1]), 2),
                }
        return results
    except Exception:
        logger.warning("Falha ao calcular as janelas dos planetas.", exc_info=True)
        return None
