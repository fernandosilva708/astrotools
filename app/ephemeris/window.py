# SPDX-License-Identifier: GPL-2.0-only
"""Melhores janelas de observação: sem Lua e por objeto.

Combina os intervalos de escuridão astronómica (Sol < −18°) com os
instantes em que a Lua está abaixo do horizonte (janela "sem Lua" da
página) e com os intervalos em que um objeto está suficientemente alto
(janela por objeto), devolvendo o trecho contínuo mais longo — a
resposta à pergunta prática do astrónomo de céu profundo: "quando é
que o céu está escuro, a Lua não contamina e o alvo está bem alto?".

Ao contrário de ``solar_dark_window`` (que devolve a primeira janela
escura), aqui são enumerados **todos** os intervalos escuros do período:
quem planeia de madrugada (Lua acima, escuridão em curso) precisa de ver
a janela sem Lua da noite seguinte. A pesquisa usa os cruzamentos
vectorizados de ``crossings`` (passo de 2 minutos para o Sol e a Lua,
10 minutos para os objetos do planeador), pelo que o custo é baixo para
o Raspberry Pi.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from app.ephemeris.service import planets, ts
from app.ephemeris.sun import ASTRO_DARKNESS_THRESHOLD, altitude_of, crossings, hours_between

logger = logging.getLogger(__name__)

# Limiar do horizonte para a Lua (graus): abaixo deste valor a Lua não
# contamina o céu — "sem Lua" significa Lua abaixo do horizonte.
_HORIZON_DEGREES = 0.0
# Limiar de altitude "bem alto" para os objetos do planeador (graus):
# acima deste valor a atmosfera é atravessada com menos espessura.
_OBJECT_MIN_ALTITUDE_DEGREES = 30.0


def _to_times(t_start_dt: datetime, window_hours: float):
    """Converte um datetime (naive assumido UTC) em ``Time`` de início e fim."""
    t_now_aware = t_start_dt if t_start_dt.tzinfo else t_start_dt.replace(tzinfo=UTC)
    t_start = ts.utc(
        t_now_aware.year,
        t_now_aware.month,
        t_now_aware.day,
        t_now_aware.hour,
        t_now_aware.minute,
    )
    return t_start, t_start + timedelta(hours=window_hours)


def above_intervals(t_start, t_end, crs, up_at_start: bool) -> list:
    """Intervalos em que o corpo está acima do limiar em ``[t_start, t_end]``.

    ``crs`` são os cruzamentos do limiar (pares ``(Time, is_up)`` devolvidos
    por ``crossings``). Quando o corpo já está acima no instantâneo inicial,
    o primeiro intervalo começa em ``t_start`` e termina na primeira descida;
    cada nascer emparelha com a descida seguinte (ou com ``t_end`` se não
    houver). Devolve os intervalos ordenados por início.
    """
    ups: list = []
    up_times = [t for t, up in crs if up]
    down_times = [t for t, up in crs if not up]
    if up_at_start:
        first_down = next((t for t in down_times if t > t_start), None)
        ups.append((t_start, first_down if first_down is not None else t_end))
    for rise in up_times:
        set_t = next((t for t in down_times if t > rise), None)
        ups.append((rise, set_t if set_t is not None else t_end))
    return sorted(ups)


def below_intervals(t_start, t_end, crs, up_at_start: bool) -> list:
    """Complemento de ``above_intervals``: corpo abaixo do limiar."""
    below: list = []
    cursor = t_start
    for s_start, s_end in above_intervals(t_start, t_end, crs, up_at_start):
        if s_start > cursor:
            below.append((cursor, s_start))
        if s_end > cursor:
            cursor = s_end
    if cursor < t_end:
        below.append((cursor, t_end))
    return below


def moonless_intervals(t_start, t_end, crs, moon_up_at_start: bool) -> list:
    """Intervalos em que a Lua está abaixo do horizonte em ``[t_start, t_end]``.

    ``crs`` são os cruzamentos de 0° da altitude lunar (pares ``(Time, is_up)``
    devolvidos por ``crossings``). Devolve uma lista de pares ``(início, fim)``
    ordenada, cobrindo o complemento dos intervalos em que a Lua está acima do
    horizonte — quando a Lua já está acima no instantâneo inicial, o primeiro
    intervalo começa no próprio ``t_start`` e termina no primeiro pôr.
    """
    return below_intervals(t_start, t_end, crs, moon_up_at_start)


def moonless_intervals_for(observer, t_start, t_end) -> list:
    """Intervalos sem Lua no período (cruzamentos da altitude lunar).

    Envolve ``moonless_intervals`` com a pesquisa de cruzamentos da Lua;
    exige o kernel DE440 (``planets["moon"]``).
    """

    def moon_alt(t):
        # Sem ``float()``: ``find_discrete`` avalia com vectores de
        # instantes e ``altitude_of`` devolve um ndarray nesse caso
        # (a comparação vectorizada ``> threshold`` funciona igual).
        return altitude_of(planets["moon"], observer, t)

    moon_up_now = moon_alt(t_start) > _HORIZON_DEGREES
    crs = crossings(moon_alt, t_start, t_end, _HORIZON_DEGREES)
    return moonless_intervals(t_start, t_end, crs, moon_up_now)


def dark_intervals(observer, t_start, t_end) -> list:
    """Todos os intervalos de escuridão astronómica (Sol < −18°) no período.

    Devolve uma lista de pares ``(início, fim)`` de ``Time`` ordenada. Um
    intervalo em curso no instantâneo inicial começa em ``t_start``; um
    intervalo ainda aberto no fim do período termina em ``t_end``. Em falha
    de efemérides devolve lista vazia (sem escuridão detetada).
    """

    def sun_alt(t):
        return altitude_of(planets["sun"], observer, t)

    try:
        dark_now = bool(sun_alt(t_start) < ASTRO_DARKNESS_THRESHOLD)
    except Exception:
        dark_now = False
    crs = crossings(sun_alt, t_start, t_end, ASTRO_DARKNESS_THRESHOLD)

    # Máquina de estados sobre os cruzamentos (ordenados): ``up=True`` é o
    # Sol a sair de abaixo do limiar (fim da escuridão) e ``up=False`` a
    # entrar (início da escuridão).
    intervals = []
    in_dark = dark_now
    dark_start = t_start if dark_now else None
    for t, up in crs:
        if up:
            if in_dark and dark_start is not None:
                intervals.append((dark_start, t))
                dark_start = None
            in_dark = False
        elif not in_dark:
            dark_start = t
            in_dark = True
    if in_dark and dark_start is not None:
        intervals.append((dark_start, t_end))
    return intervals


def _longest_intersection(intervals_a: list, intervals_b: list):
    """Trecho contínuo mais longo da intersecção de duas listas de intervalos.

    Devolve ``(início, fim)`` ou ``None`` quando não há intersecção.
    """
    best = None
    best_hours = 0.0
    for a_start, a_end in intervals_a:
        for b_start, b_end in intervals_b:
            lo = max(a_start, b_start)
            hi = min(a_end, b_end)
            if hi > lo:
                span = hours_between(lo, hi)
                if span > best_hours:
                    best = (lo, hi)
                    best_hours = span
    return best


def best_moonless_window(observer, t_start_dt: datetime, window_hours: float = 24.0) -> dict | None:
    """Melhor janela contínua de céu escuro sem Lua no período pedido.

    Intersecta todos os intervalos de escuridão astronómica com os intervalos
    em que a Lua está abaixo do horizonte e devolve o trecho mais longo:
    ``{"start", "end", "hours"}`` com ``Time`` de Skyfield e ``hours``
    arredondado a duas casas. Quando não há janela válida no período (a Lua
    domina toda a escuridão, ou não há escuridão astronómica), devolve
    ``{"start": None, "end": None, "hours": 0.0}``; em falha de cálculo
    devolve ``None`` — o chamador omite o cartão (degradação graciosa).

    ``t_start_dt`` pode ser UTC naive (assumido UTC) ou aware. Os corpos
    (Sol e Lua) são lidos de ``planets`` (exige o kernel DE440); sem ele,
    a função devolve ``None`` ou zeros — o chamador degrada graciosamente.
    """
    try:
        t_start, t_end = _to_times(t_start_dt, window_hours)
        darks = dark_intervals(observer, t_start, t_end)
        if not darks:
            return {"start": None, "end": None, "hours": 0.0}
        moonless = moonless_intervals_for(observer, t_start, t_end)
        best = _longest_intersection(darks, moonless)
        if best is None:
            return {"start": None, "end": None, "hours": 0.0}
        return {
            "start": best[0],
            "end": best[1],
            "hours": round(hours_between(best[0], best[1]), 2),
        }
    except Exception:
        logger.warning("Falha ao calcular a melhor janela sem Lua.", exc_info=True)
        return None


def best_object_window(
    observer,
    star,
    t_start_dt: datetime,
    window_hours: float = 24.0,
    min_altitude_deg: float = _OBJECT_MIN_ALTITUDE_DEGREES,
    darks: list | None = None,
    moonless: list | None = None,
) -> dict | None:
    """Melhor janela contínua para um objeto: alto, céu escuro e sem Lua.

    Intersecta os intervalos em que o objeto está acima de
    ``min_altitude_deg`` (predefinição 30°, atmosfera atravessada com menos
    espessura) com a escuridão astronómica e com os instantes sem Lua, e
    devolve o trecho mais longo no formato de ``best_moonless_window``
    (zeros sem janela válida; ``None`` em falha — degradação graciosa).

    ``darks`` e ``moonless`` podem ser pré-computados (o planeador calcula
    as duas listas uma única vez e partilha pelos cartões de objeto); sem
    elas são calculadas aqui, ao custo de mais uma pesquisa de cruzamentos.
    """
    try:
        t_start, t_end = _to_times(t_start_dt, window_hours)
        if darks is None:
            darks = dark_intervals(observer, t_start, t_end)
        if not darks:
            return {"start": None, "end": None, "hours": 0.0}
        if moonless is None:
            moonless = moonless_intervals_for(observer, t_start, t_end)

        def star_alt(t):
            return altitude_of(star, observer, t)

        # Passo de 10 minutos: granularidade suficiente para planear (os
        # limites da janela são aproximados) e barata para o Raspberry Pi
        # — o planeador calcula esta janela por objeto visível.
        up_now = bool(star_alt(t_start) > min_altitude_deg)
        crs = crossings(star_alt, t_start, t_end, min_altitude_deg, step_minutes=10.0)
        high = above_intervals(t_start, t_end, crs, up_now)

        # Intersecção tripla: primeiro todos os trechos "alto ∩ escuro",
        # depois o trecho contínuo mais longo da intersecção com os
        # instantes sem Lua (interseccionar por pares "mais longo primeiro"
        # daria resposta errada quando o trecho escuro mais longo tem pouco
        # sem Lua e um trecho mais curto tem muito).
        segs = []
        for h_start, h_end in high:
            for d_start, d_end in darks:
                lo = max(h_start, d_start)
                hi = min(h_end, d_end)
                if hi > lo:
                    segs.append((lo, hi))
        best = _longest_intersection(segs, moonless)
        if best is None:
            return {"start": None, "end": None, "hours": 0.0}
        return {
            "start": best[0],
            "end": best[1],
            "hours": round(hours_between(best[0], best[1]), 2),
        }
    except Exception:
        logger.warning("Falha ao calcular a melhor janela do objeto.", exc_info=True)
        return None
