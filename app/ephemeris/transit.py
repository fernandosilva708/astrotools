# SPDX-License-Identifier: GPL-2.0-only
"""Culminação (transito) de corpos celestes: instantâneo de altitude máxima.

Partilhado pelas efemérides (``/ephemeris/calculate``) para indicar quando é
que um alvo atinge a altitude máxima nas 24 horas seguintes — informação
essencial para planear o melhor instante de observação (um alvo culminante
está o mais alto possível, com menos atmosfera para atravessar). A pesquisa
é por amostragem da altitude em passos de 10 minutos, seguida de refinação
com passos de 1 minuto à volta do pico: barata o suficiente para um
Raspberry Pi e precisa ao minuto para planeamento visual.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

# Passos de amostragem em minutos: grosseiro para varrer a janela e fino para
# refinar o pico grosseiro na vizinhança imediata.
_COARSE_STEP_MINUTES = 10
_FINE_STEP_MINUTES = 1


def find_transit(observer, body, t_start, hours: int = 24) -> tuple[datetime | None, float | None]:
    """Instantâneo UTC e altitude máxima de culminação na janela ``[t_start, +hours]``.

    ``observer`` e ``body`` seguem a interface do Skyfield (o chamador fornece
    o corpo — ex.: ``planets["mars"]`` ou um ``Star`` — para o módulo não
    depender do carregamento do kernel). Amostra a altitude em passos de 10
    minutos e refina o máximo com passos de 1 minuto dentro da janela.
    Devolve ``(instante_utc, altitude_maxima_graus)`` com ``instante_utc`` um
    ``datetime`` com fuso UTC; ``(None, None)`` em falha de cálculo ou quando
    o instante não é um datetime real (observadores simulados nos testes),
    para o chamador degradar graciosamente (omitir as linhas de culminação).
    """
    try:
        total_minutes = hours * 60
        best_alt: float | None = None
        best_minute = 0
        minute = 0
        while minute <= total_minutes:
            alt = float(
                observer.at(t_start + timedelta(minutes=minute))
                .observe(body)
                .apparent()
                .altaz()[0]
                .degrees
            )
            if best_alt is None or alt > best_alt:
                best_alt = alt
                best_minute = minute
            minute += _COARSE_STEP_MINUTES
        if best_alt is None:
            return None, None
        # Refinação fina dentro da janela, à volta do pico grosseiro.
        lo = max(0, best_minute - _COARSE_STEP_MINUTES)
        hi = min(total_minutes, best_minute + _COARSE_STEP_MINUTES)
        minute = lo
        while minute <= hi:
            alt = float(
                observer.at(t_start + timedelta(minutes=minute))
                .observe(body)
                .apparent()
                .altaz()[0]
                .degrees
            )
            if alt > best_alt:
                best_alt = alt
                best_minute = minute
            minute += _FINE_STEP_MINUTES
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
