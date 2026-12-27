# SPDX-License-Identifier: GPL-2.0-only
"""Janela de visibilidade de corpos celestes: culminação e nascer/pôr.

Partilhado pelas efemérides (``/ephemeris/calculate``) para responder às duas
perguntas práticas do planeamento de uma sessão de observação:

* **Culminação (transito)** — quando é que o alvo atinge a altitude máxima
  nas 24 horas seguintes (o melhor instante, com menos atmosfera para
  atravessar);
* **Nascer/pôr** — quando o alvo cruza o horizonte nas 24 horas seguintes
  (a janela em que é observável).

A pesquisa é por amostragem da altitude em passos de 10 minutos, seguida de
refinação com passos de 1 minuto: barata o suficiente para um Raspberry Pi e
precisa ao minuto para planeamento visual.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

# Passos de amostragem em minutos: grosseiro para varrer a janela e fino para
# refinar o pico grosseiro na vizinhança imediata.
_COARSE_STEP_MINUTES = 10
_FINE_STEP_MINUTES = 1

# Limiar do horizonte para os cruzamentos de nascer/pôr (graus).
_HORIZON_DEGREES = 0.0


def _altitude_at(observer, body, moment) -> float:
    """Altitude aparente (graus) do corpo para o instantâneo dado."""
    return float(observer.at(moment).observe(body).apparent().altaz()[0].degrees)


def find_transit(
    observer,
    body,
    t_start,
    hours: int = 24,
    coarse_step_minutes: int = _COARSE_STEP_MINUTES,
    fine_step_minutes: int = _FINE_STEP_MINUTES,
) -> tuple[datetime | None, float | None]:
    """Instantâneo UTC e altitude máxima de culminação na janela ``[t_start, +hours]``.

    ``observer`` e ``body`` seguem a interface do Skyfield (o chamador fornece
    o corpo — ex.: ``planets["mars"]`` ou um ``Star`` — para o módulo não
    depender do carregamento do kernel). Amostra a altitude em passos de 10
    minutos e refina o máximo com passos de 1 minuto dentro da janela.
    Devolve ``(instante_utc, altitude_maxima_graus)`` com ``instante_utc`` um
    ``datetime`` com fuso UTC; ``(None, None)`` em falha de cálculo ou quando
    o instante não é um datetime real (observadores simulados nos testes),
    para o chamador degradar graciosamente (omitir as linhas de culminação).

    Os passos são parametrizáveis para chamadores com orçamento de tempo
    apertado (ex.: o planeador, que calcula a culminação de vários objetos e
    só precisa de granularidade ao quarto de hora): ``coarse_step_minutes``
    define o passo de varredura e ``fine_step_minutes`` o passo da refinação
    à volta do pico grosseiro.
    """
    try:
        total_minutes = hours * 60
        best_alt: float | None = None
        best_minute = 0
        minute = 0
        while minute <= total_minutes:
            alt = _altitude_at(observer, body, t_start + timedelta(minutes=minute))
            if best_alt is None or alt > best_alt:
                best_alt = alt
                best_minute = minute
            minute += coarse_step_minutes
        if best_alt is None:
            return None, None
        # Refinação fina dentro da janela, à volta do pico grosseiro.
        lo = max(0, best_minute - coarse_step_minutes)
        hi = min(total_minutes, best_minute + coarse_step_minutes)
        minute = lo
        while minute <= hi:
            alt = _altitude_at(observer, body, t_start + timedelta(minutes=minute))
            if alt > best_alt:
                best_alt = alt
                best_minute = minute
            minute += fine_step_minutes
        moment = t_start + timedelta(minutes=best_minute)
        if hasattr(moment, "utc_datetime"):
            moment = moment.utc_datetime()
        if not isinstance(moment, datetime):
            # Instante simulado (testes com MagicMock): degrada graciosamente.
            return None, None
        return moment, best_alt
    except Exception:
        logger.warning("Falha ao calcular a culminação do alvo.", exc_info=True)
        return None, None


def find_rise_set(
    observer, body, t_start, hours: int = 24
) -> tuple[datetime | None, datetime | None]:
    """Primeiro nascer e pôr (UTC aware) na janela ``[t_start, +hours]``.

    Amostra a altitude em passos de 10 minutos, detecta os cruzamentos do
    horizonte (0°) e refina cada cruzamento por busca binária ao minuto.
    Devolve ``(rise, set)`` com ``None`` em cada extremidade quando não há
    cruzamento nesse sentido dentro da janela (ex.: corpo circumpolar sempre
    acima do horizonte), ``(None, None)`` em falha de cálculo ou com
    instantes simulados — o chamador degrada graciosamente omitindo as linhas.
    """
    try:
        total_minutes = hours * 60
        rise: datetime | None = None
        set_time: datetime | None = None
        prev_alt: float | None = None
        prev_minute = 0
        minute = 0
        while minute <= total_minutes:
            alt = _altitude_at(observer, body, t_start + timedelta(minutes=minute))
            if prev_alt is not None:
                if rise is None and prev_alt <= _HORIZON_DEGREES < alt:
                    rise = _refine_crossing(observer, body, t_start, prev_minute, minute, up=True)
                elif set_time is None and prev_alt > _HORIZON_DEGREES >= alt:
                    set_time = _refine_crossing(
                        observer, body, t_start, prev_minute, minute, up=False
                    )
            prev_alt = alt
            prev_minute = minute
            minute += _COARSE_STEP_MINUTES
        # Guard de tipo: instantes simulados (testes com MagicMock) degradam.
        if rise is not None and not isinstance(rise, datetime):
            rise = None
        if set_time is not None and not isinstance(set_time, datetime):
            set_time = None
        return rise, set_time
    except Exception:
        logger.warning("Falha ao calcular o nascer/pôr do alvo.", exc_info=True)
        return None, None


def _refine_crossing(observer, body, t_start, lo: int, hi: int, up: bool) -> datetime:
    """Refina um cruzamento do horizonte entre os minutos ``lo`` e ``hi``.

    Busca binária até restar 1 minuto: para um nascer (``up=True``) devolve
    o primeiro minuto com altitude > 0°; para um pôr devolve o último minuto
    com altitude > 0° (o instantâneo imediatamente anterior a cair).
    """
    while hi - lo > 1:
        mid = (lo + hi) // 2
        alt = _altitude_at(observer, body, t_start + timedelta(minutes=mid))
        if up:
            if alt > _HORIZON_DEGREES:
                hi = mid
            else:
                lo = mid
        else:
            if alt > _HORIZON_DEGREES:
                lo = mid
            else:
                hi = mid
    moment = t_start + timedelta(minutes=hi if up else lo)
    if hasattr(moment, "utc_datetime"):
        moment = moment.utc_datetime()
    return moment
