# SPDX-License-Identifier: GPL-2.0-only
"""Passagens de satélites: quando um satélite cruza um limiar de altitude.

Preenche a lacuna da página de satélites — a distância instantânea existia,
mas não a previsão de passagens ("quando passarei a ISS sobre a minha
posição?"). A amostragem da altitude é **vectorizada** (todos os instantes da
janela numa única avaliação do Skyfield): ~60 ms para 24 h a 1 minuto, barato
para o Raspberry Pi. Os cruzamentos são refinados por busca binária ao
minuto e o instante do pico é interpolado ao segundo.

O padrão de cálculo é o do vector topocêntrico directo ``satelite - topos``
(o mesmo da rota ``/ephemeris/calculate`` para satélites): sem correção de
aberração/tempo de luz — irrelevante para objectos a centenas de quilómetros
— e com o argumento ``temperature_C='standard'`` para aplicar refacção
atmosférica (mesma convenção que as restantes efemérides da app).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

# Limiar de altitude por omissão para as passagens (graus): acima de 10° o
# satélite já está bem visível (menos atmosfera e melhor contraste com o
# céu nocturno).
PASS_MIN_ALTITUDE_DEGREES = 10.0

# Amostragem da varredura: 1 minuto (vectorizada, barata no Pi).
_COARSE_STEP_MINUTES = 1

# Janela máxima de passagens: 24 horas (uma órbita LEO dura ~90 minutos,
# por isso há sempre várias passagens num dia).
_MAX_PASSES_DEFAULT = 24


def _altitude_at(observer, t: Any) -> float:
    """Altitude aparente (graus) com refacção padrão para um instante dado."""
    alt, _az, _dist = observer.at(t).altaz(temperature_C="standard")
    return float(alt.degrees)


def _crossing_minute(
    observer,
    t_start: datetime,
    lo_minute: int,
    hi_minute: int,
    threshold: float,
    up: bool,
) -> datetime:
    """Refina um cruzamento do limiar entre os minutos ``lo`` e ``hi``.

    Busca binária até restar 1 minuto: para um nascer (``up=True``) devolve
    o primeiro minuto com altitude > limiar; para um pôr devolve o último
    minuto acima do limiar (o instantâneo imediatamente anterior a descer).
    """
    while hi_minute - lo_minute > 1:
        mid = (lo_minute + hi_minute) // 2
        alt = _altitude_at(observer, t_start + timedelta(minutes=mid))
        if up:
            if alt > threshold:
                hi_minute = mid
            else:
                lo_minute = mid
        else:
            if alt > threshold:
                lo_minute = mid
            else:
                hi_minute = mid
    return t_start + timedelta(minutes=hi_minute if up else lo_minute)


def find_passes(
    observer,
    t_start: datetime,
    hours: int = _MAX_PASSES_DEFAULT,
    min_altitude_degrees: float = PASS_MIN_ALTITUDE_DEGREES,
    max_passes: int = 5,
) -> list[dict[str, Any]]:
    """Passagens do satélite acima do limiar nas próximas ``hours`` horas.

    ``observer`` é o vector topocêntrico ``satelite - topos`` (mesmo padrão
    da rota ``/ephemeris/calculate`` para satélites). Devolve uma lista de
    dicts ``{"start", "peak", "end", "max_altitude", "azimuth"}`` com
    ``datetime`` UTC aware, ordenados cronologicamente e limitado a
    ``max_passes``. Em falha de cálculo devolve lista vazia (degradação
    graciosa — o cliente mostra "sem passagens" em vez de rebentar).
    """
    passes: list[dict[str, Any]] = []
    try:
        total_minutes = hours * 60
        # Amostragem vectorizada de toda a janela numa única avaliação.
        moments = [t_start + timedelta(minutes=m) for m in range(total_minutes + 1)]
        from app.ephemeris.service import ts  # import lazy: sem kernel na importação

        times = ts.utc(
            [m.year for m in moments],
            [m.month for m in moments],
            [m.day for m in moments],
            [m.hour for m in moments],
            [m.minute for m in moments],
        )
        alt, az, _dist = observer.at(times).altaz(temperature_C="standard")
        altitudes = [float(value) for value in alt.degrees]
        azimuths = [float(value) for value in az.degrees]

        minute = 1
        in_pass = False
        # ``start`` só é lido quando ``in_pass`` é True, o que exige ter
        # passado pelo ramo de nascer; a inicialização mantém o tipo fechado.
        start = t_start
        pass_start_minute = 0
        peak_alt = -90.0
        peak_minute = 0
        while minute <= total_minutes and len(passes) < max_passes:
            alt_value = altitudes[minute]
            if not in_pass and alt_value > min_altitude_degrees:
                # Nascer: o cruzamento está entre os minutos anteriores
                # (abaixo do limiar) e este (acima).
                start = _crossing_minute(
                    observer, t_start, minute - 1, minute, min_altitude_degrees, up=True
                )
                in_pass = True
                pass_start_minute = minute
                peak_alt = alt_value
                peak_minute = minute
            elif in_pass:
                if alt_value > peak_alt:
                    peak_alt = alt_value
                    peak_minute = minute
                if alt_value <= min_altitude_degrees:
                    # Pôr: refina o cruzamento à descida.
                    end = _crossing_minute(
                        observer, t_start, minute - 1, minute, min_altitude_degrees, up=False
                    )
                    passes.append(
                        _build_pass(
                            t_start,
                            start,
                            end,
                            peak_minute,
                            peak_alt,
                            azimuths[peak_minute],
                        )
                    )
                    in_pass = False
            minute += 1
        if in_pass and len(passes) < max_passes:
            # Passagem em curso no fim da janela: termina no último minuto.
            passes.append(
                _build_pass(
                    t_start,
                    t_start + timedelta(minutes=pass_start_minute),
                    t_start + timedelta(minutes=total_minutes),
                    peak_minute,
                    peak_alt,
                    azimuths[peak_minute],
                )
            )
        return passes
    except Exception:
        logger.warning("Falha ao calcular as passagens do satélite.", exc_info=True)
        return []


def _build_pass(
    t_start: datetime,
    start: datetime,
    end: datetime,
    peak_minute: int,
    max_altitude: float,
    azimuth: float,
) -> dict[str, Any]:
    """Constrói o registo final de uma passagem (instantes UTC aware)."""
    return {
        "start": start,
        "peak": t_start + timedelta(minutes=peak_minute),
        "end": end,
        "max_altitude": max_altitude,
        "azimuth": azimuth,
    }
