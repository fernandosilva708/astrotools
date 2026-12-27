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

import math
from datetime import datetime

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
