# SPDX-License-Identifier: GPL-2.0-only
"""Planeamento vectorizado de catálogo: altitudes, culminação e janelas.

O planeador de sessão sugere objetos visíveis no céu local. Com o catálogo
completo (110 Messier + Polaris) a abordagem ingénua — uma avaliação de
efemérides por objeto, por instante — custava ~12 s, inaceitável no Raspberry
Pi. A solução é a **vectorização por pilha**: o Skyfield aceita um ``Star``
com arrays de RA/Dec (estrela empilhada) e ``observe()`` devolve um array de
resultados, pelo que avaliar as 111 estrelas por instante custa o mesmo que
avaliar uma (~1 ms em vez de ~90 ms).

Reproduz os contratos das funções escalares partilhadas (``find_transit`` em
``app.ephemeris.visibility`` e ``best_object_window`` em
``app.ephemeris.window``) processando todo o catálogo de uma vez:

* ``catalog_altitudes`` — altitude/azimute de todas as estrelas no instante
  dado (uma única avaliação empilhada);
* ``catalog_transits`` — culminação por objeto, com varrimento grosseiro
  empilhado e refinação fina empilhada nos instantes distintos necessários;
* ``catalog_object_windows`` — melhor janela contínua "acima do limiar ∩ céu
  escuro ∩ sem Lua" por objeto, com os cruzamentos detetados na amostragem
  empilhada de 10 minutos (os limites da janela têm a granularidade da
  amostragem, suficiente para planear).

Em falha de cálculo as funções devolvem ``None`` — o chamador omite os campos
correspondentes (degradação graciosa), tal como os módulos escalares.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta

import numpy as np
from skyfield.api import Star

from app.ephemeris.sun import hours_between
from app.ephemeris.window import _longest_intersection

logger = logging.getLogger(__name__)

# Passo de amostragem da janela por objeto (minutos): granularidade
# suficiente para planear e barata — uma avaliação empilhada por instante.
_WINDOW_STEP_MINUTES = 10

# Limiar de altitude "bem alto" para a janela por objeto (graus): acima deste
# valor a atmosfera é atravessada com menos espessura.
_OBJECT_MIN_ALTITUDE_DEGREES = 30.0


def _stacked_star(objects: Sequence[dict]) -> Star:
    """``Star`` empilhado a partir de entradas ``ra`` (horas)/``dec`` (graus)."""
    return Star(
        ra_hours=np.array([float(obj["ra"]) for obj in objects]),
        dec_degrees=np.array([float(obj["dec"]) for obj in objects]),
    )


def _single_star(obj: dict) -> Star:
    """``Star`` escalar a partir de uma entrada ``ra``/``dec`` do catálogo."""
    return Star(ra_hours=float(obj["ra"]), dec_degrees=float(obj["dec"]))


def catalog_altitudes(observer, objects: Sequence[dict], moment):
    """Altitudes e azimutes (graus) de todo o catálogo no instante dado.

    Devolve dois arrays 1-D (um valor por objeto) ou ``(None, None)`` em
    falha de cálculo. Resultados escalares (observadores simulados nos
    testes) são distribuídos por todos os objetos, permitindo exercitar a
    rota sem kernel real.
    """
    try:
        if not objects:
            return np.array([]), np.array([])
        star = _stacked_star(objects)
        alt, az, _ = observer.at(moment).observe(star).apparent().altaz()
        alts = np.asarray(alt.degrees)
        azs = np.asarray(az.degrees)
        if alts.ndim == 0:
            alts = np.full(len(objects), float(alts))
            azs = np.full(len(objects), float(azs))
        elif alts.shape[0] != len(objects):
            return None, None
        return alts, azs
    except Exception:
        logger.warning("Falha ao calcular as altitudes do catálogo.", exc_info=True)
        return None, None


def catalog_altitude_series(
    observer, objects: Sequence[dict], moments: Sequence
) -> np.ndarray | None:
    """Matriz de altitudes (instantes × objetos) por pilha de ``Star``.

    Uma avaliação empilhada por instante (em vez de uma por objeto/instante):
    com o catálogo completo e ~50 instantes da noite, o painel "Esta Noite"
    despacha ~5000 avaliações escalares em ~50 empilhadas. Devolve um array
    2-D ou ``None`` em falha de cálculo (o chamador usa o caminho escalar).
    Resultados escalares (observadores simulados nos testes) são distribuídos
    por todos os objetos.
    """
    try:
        if not objects:
            return np.zeros((len(moments), 0))
        if not moments:
            return np.zeros((0, len(objects)))
        star = _stacked_star(objects)
        rows: list[np.ndarray] = []
        for moment in moments:
            alt, _, _ = observer.at(moment).observe(star).apparent().altaz()
            alts = np.asarray(alt.degrees, dtype=float)
            if alts.ndim == 0:
                alts = np.full(len(objects), float(alts))
            elif alts.shape[0] != len(objects):
                return None
            rows.append(alts)
        return np.array(rows)
    except Exception:
        logger.warning("Falha ao calcular as séries de altitudes do catálogo.", exc_info=True)
        return None


def catalog_transits(
    observer,
    objects: Sequence[dict],
    t_start,
    hours: int = 24,
    coarse_step_minutes: int = 30,
    fine_step_minutes: int = 5,
) -> list[datetime | None] | None:
    """Culminação (instante de altitude máxima) por objeto na janela dada.

    Reproduz o contrato de ``find_transit`` (``app.ephemeris.visibility``)
    com os mesmos passos parametrizáveis, mas vectorizado: o varrimento
    grosseiro é empilhado (um instante para todo o catálogo) e a refinação
    fina avalia a pilha apenas nos instantes distintos necessários (as
    janelas finas dos vários objetos sobrepõem-se bastante). Devolve uma
    lista de ``datetime`` UTC (``None`` por objeto em falha/instante
    simulado) ou ``None`` em falha global — o chamador omite os campos.
    """
    try:
        if not objects:
            return []
        star = _stacked_star(objects)
        total_minutes = hours * 60

        # Varrimento grosseiro empilhado: todos os instantes para todo o
        # catálogo (uma avaliação por instante, barata).
        coarse_minutes = list(range(0, total_minutes + 1, coarse_step_minutes))
        coarse_alts = []
        for minute in coarse_minutes:
            moment = t_start + timedelta(minutes=minute)
            alt, _, _ = observer.at(moment).observe(star).apparent().altaz()
            coarse_alts.append(np.asarray(alt.degrees))
        coarse_arr = np.array(coarse_alts)
        if coarse_arr.ndim != 2 or coarse_arr.shape[1] != len(objects):
            # Sem matriz por objeto (observadores simulados): degrada.
            return None
        best_idx = np.argmax(coarse_arr, axis=0)

        # Janelas finas por objeto e instantes distintos necessários.
        windows: list[tuple[int, int, int]] = []
        needed_minutes: set[int] = set()
        for j in range(len(objects)):
            peak_minute = int(best_idx[j]) * coarse_step_minutes
            lo = max(0, peak_minute - coarse_step_minutes)
            hi = min(total_minutes, peak_minute + coarse_step_minutes)
            windows.append((peak_minute, lo, hi))
            needed_minutes.update(range(lo, hi + 1, fine_step_minutes))

        # Refinação fina empilhada: um instante distinto avaliado uma vez.
        fine_alts: dict[int, np.ndarray] = {}
        for minute in sorted(needed_minutes):
            moment = t_start + timedelta(minutes=minute)
            alt, _, _ = observer.at(moment).observe(star).apparent().altaz()
            fine_alts[minute] = np.asarray(alt.degrees)

        moments: list[datetime | None] = []
        for j in range(len(objects)):
            peak_minute, lo, hi = windows[j]
            best_alt = float(coarse_arr[int(best_idx[j]), j])
            best_minute = peak_minute
            for minute in range(lo, hi + 1, fine_step_minutes):
                alt = float(fine_alts[minute][j])
                if alt > best_alt:
                    best_alt = alt
                    best_minute = minute
            moment = t_start + timedelta(minutes=best_minute)
            if hasattr(moment, "utc_datetime"):
                moment = moment.utc_datetime()
            if not isinstance(moment, datetime):
                # Instante simulado (testes com MagicMock): degrada.
                moments.append(None)
            else:
                moments.append(moment)
        return moments
    except Exception:
        logger.warning("Falha ao calcular as culminações do catálogo.", exc_info=True)
        return None


def _high_intervals_minutes(
    alts_column: np.ndarray, total_minutes: int, step: int, threshold: float
) -> list[tuple[int, int]]:
    """Intervalos (em minutos) em que uma coluna de altitudes excede o limiar.

    ``alts_column[r]`` é a altitude no instante ``r * step``. A máquina de
    estados percorre os pares de amostras consecutivas: uma subida fixa o
    início no instante garantidamente acima (``(r + 1) * step``) e uma
    descida fixa o fim no último instante garantidamente acima (``r * step``)
    — o intervalo nunca promete altitude acima do limiar fora dela. Um pico
    isolado entre duas amostras gera um intervalo de duração nula, que é
    descartado (mesma limitação da amostragem de 10 minutos escalar).
    """
    intervals: list[tuple[int, int]] = []
    n_samples = len(alts_column)
    if n_samples == 0:
        return intervals
    above = bool(alts_column[0] > threshold)
    start = 0 if above else None
    for r in range(n_samples - 1):
        now_above = bool(alts_column[r] > threshold)
        next_above = bool(alts_column[r + 1] > threshold)
        if not now_above and next_above:
            start = (r + 1) * step
        elif now_above and not next_above:
            if start is not None and r * step > start:
                intervals.append((start, r * step))
            start = None
    if start is not None and total_minutes > start:
        intervals.append((start, total_minutes))
    return intervals


def catalog_object_windows(
    observer,
    objects: Sequence[dict],
    t_start,
    t_end,
    darks: list,
    moonless: list,
    min_altitude_deg: float = _OBJECT_MIN_ALTITUDE_DEGREES,
) -> list[dict | None] | None:
    """Melhor janela contínua "alto ∩ escuro ∩ sem Lua" por objeto.

    Reproduz o contrato de ``best_object_window`` (``app.ephemeris.window``)
    mas vectorizado: a amostragem de altitude é a pilha empilhada de 10 em 10
    minutos (uma avaliação por instante para todo o catálogo), os
    cruzamentos do limiar são os da amostragem e a intersecção tripla usa os
    intervalos ``darks``/``moonless`` pré-computados uma única vez pela rota
    (trecho contínuo mais longo, mesma lógica escalar).

    Devolve uma lista de dicts ``{"start", "end", "hours"}`` (``Time`` de
    Skyfield) alinhada com ``objects`` (``None`` por objeto sem janela
    válida), ou ``None`` em falha global — o chamador omite os campos.
    """
    try:
        if not objects or not darks:
            return None
        star = _stacked_star(objects)
        delta = t_end - t_start
        if hasattr(delta, "total_seconds"):
            total_minutes = int(delta.total_seconds() // 60)
        else:
            total_minutes = int(float(delta) * 1440)
        step = _WINDOW_STEP_MINUTES
        alts = []
        for minute in range(0, total_minutes + 1, step):
            moment = t_start + timedelta(minutes=minute)
            alt, _, _ = observer.at(moment).observe(star).apparent().altaz()
            alts.append(np.asarray(alt.degrees))
        alt_arr = np.array(alts)
        if alt_arr.ndim != 2 or alt_arr.shape[1] != len(objects):
            return None

        results: list[dict | None] = []
        for j in range(len(objects)):
            segments = _high_intervals_minutes(alt_arr[:, j], total_minutes, step, min_altitude_deg)
            if not segments:
                results.append(None)
                continue
            high = [
                (t_start + timedelta(minutes=lo), t_start + timedelta(minutes=hi))
                for lo, hi in segments
            ]
            # Intersecção tripla: primeiro todos os trechos "alto ∩ escuro",
            # depois o trecho contínuo mais longo com os instantes sem Lua
            # (mesma ordem de best_object_window).
            segs = []
            for h_start, h_end in high:
                for d_start, d_end in darks:
                    lo = max(h_start, d_start)
                    hi = min(h_end, d_end)
                    if hi > lo:
                        segs.append((lo, hi))
            best = _longest_intersection(segs, moonless)
            if best is None:
                results.append(None)
            else:
                results.append(
                    {
                        "start": best[0],
                        "end": best[1],
                        "hours": round(hours_between(best[0], best[1]), 2),
                    }
                )
        return results
    except Exception:
        logger.warning("Falha ao calcular as janelas do catálogo.", exc_info=True)
        return None
