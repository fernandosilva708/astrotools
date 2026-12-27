# SPDX-License-Identifier: GPL-2.0-only
"""Melhor janela de observação sem interferência da Lua.

Combina os intervalos de escuridão astronómica (Sol < −18°) com os
instantes em que a Lua está abaixo do horizonte, devolvendo o trecho
contínuo mais longo — a resposta à pergunta prática do astrónomo de céu
profundo: "quando é que o céu está escuro e a Lua não contamina?".

Ao contrário de ``solar_dark_window`` (que devolve a primeira janela
escura), aqui são enumerados **todos** os intervalos escuros do período:
quem planeia de madrugada (Lua acima, escuridão em curso) precisa de ver
a janela sem Lua da noite seguinte. A pesquisa usa os cruzamentos
vectorizados de ``crossings`` (passo de 2 minutos), pelo que o custo é
baixo para o Raspberry Pi.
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


def moonless_intervals(t_start, t_end, crs, moon_up_at_start: bool) -> list:
    """Intervalos em que a Lua está abaixo do horizonte em ``[t_start, t_end]``.

    ``crs`` são os cruzamentos de 0° da altitude lunar (pares ``(Time, is_up)``
    devolvidos por ``crossings``). Devolve uma lista de pares ``(início, fim)``
    ordenada, cobrindo o complemento dos intervalos em que a Lua está acima do
    horizonte — quando a Lua já está acima no instantâneo inicial, o primeiro
    intervalo começa no próprio ``t_start`` e termina no primeiro pôr.
    """
    moon_up: list = []
    up_times = [t for t, up in crs if up]
    down_times = [t for t, up in crs if not up]
    if moon_up_at_start:
        first_set = next((t for t in down_times if t > t_start), None)
        moon_up.append((t_start, first_set if first_set is not None else t_end))
    for rise in up_times:
        set_t = next((t for t in down_times if t > rise), None)
        moon_up.append((rise, set_t if set_t is not None else t_end))
    # Complemento: intervalos entre o fim de cada "Lua acima" e o seguinte.
    moonless: list = []
    cursor = t_start
    for m_start, m_end in sorted(moon_up):
        if m_start > cursor:
            moonless.append((cursor, m_start))
        if m_end > cursor:
            cursor = m_end
    if cursor < t_end:
        moonless.append((cursor, t_end))
    return moonless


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
        t_now_aware = t_start_dt if t_start_dt.tzinfo else t_start_dt.replace(tzinfo=UTC)
        t_start = ts.utc(
            t_now_aware.year,
            t_now_aware.month,
            t_now_aware.day,
            t_now_aware.hour,
            t_now_aware.minute,
        )
        t_end = t_start + timedelta(hours=window_hours)

        darks = dark_intervals(observer, t_start, t_end)
        if not darks:
            return {"start": None, "end": None, "hours": 0.0}

        def moon_alt(t):
            # Sem ``float()``: ``find_discrete`` avalia com vectores de
            # instantes e ``altitude_of`` devolve um ndarray nesse caso
            # (a comparação vectorizada ``> threshold`` funciona igual).
            return altitude_of(planets["moon"], observer, t)

        moon_up_now = moon_alt(t_start) > _HORIZON_DEGREES
        crs = crossings(moon_alt, t_start, t_end, _HORIZON_DEGREES)
        moonless = moonless_intervals(t_start, t_end, crs, moon_up_now)

        # Intersecção de cada intervalo sem Lua com cada intervalo escuro;
        # fica o trecho contínuo mais longo (o melhor para uma sessão de céu
        # profundo sem contaminação lunar).
        best = None
        best_hours = 0.0
        for d_start, d_end in darks:
            for m_start, m_end in moonless:
                lo = max(m_start, d_start)
                hi = min(m_end, d_end)
                if hi > lo:
                    span = hours_between(lo, hi)
                    if span > best_hours:
                        best = (lo, hi)
                        best_hours = span
        if best is None:
            return {"start": None, "end": None, "hours": 0.0}
        return {"start": best[0], "end": best[1], "hours": round(best_hours, 2)}
    except Exception:
        logger.warning("Falha ao calcular a melhor janela sem Lua.", exc_info=True)
        return None
