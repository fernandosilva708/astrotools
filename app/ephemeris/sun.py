# SPDX-License-Identifier: GPL-2.0-only
"""Cálculos solares partilhados: janela escura astronómica e cruzamentos.

Extracción de ``app/tonight/service.py`` para que outros módulos (o planeador
de sessão) reutilizem a mesma lógica de escuridão astronómica (Sol < −18°)
sem duplicar código. As funções mantêm a assinatura vectorizada exigida pelo
``find_discrete`` do Skyfield.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from skyfield.searchlib import find_discrete

from app.ephemeris.service import planets, ts

logger = logging.getLogger(__name__)

# Limiar de escuridão astronómica em graus: abaixo deste valor o céu está
# suficientemente escuro para observação de objectos de céu profundo.
ASTRO_DARKNESS_THRESHOLD = -18.0

# Limiares do estado do céu num instante dado (altitude do Sol em graus).
# O limiar do horizonte é o aparente (−0,833°, refração incluída); os de
# crepúsculo civil/náutico/astronómico são os valores standard de alfândega
# e navegação. As chaves i18n vivem nas constantes abaixo (a guarda de chaves
# mortas reconhece-as como consumidoras).
SUN_UP_THRESHOLD = -0.833
CIVIL_TWILIGHT_THRESHOLD = -6.0
NAUTICAL_TWILIGHT_THRESHOLD = -12.0

# Estado do céu → (rótulo PT, chave i18n). O rótulo PT é o fallback visível
# quando o cliente não consegue traduzir a chave (mesmo padrão da fase lunar).
SKY_STATE_KEYS = {
    "day": ("Dia", "eph_sky_day"),
    "civil": ("Crepúsculo Civil", "eph_sky_civil"),
    "nautical": ("Crepúsculo Náutico", "eph_sky_nautical"),
    "astronomical": ("Crepúsculo Astronómico", "eph_sky_astronomical"),
    "night": ("Noite Astronómica", "eph_sky_night"),
}


def twilight_state(altitude_deg: float) -> tuple[str, str]:
    """Estado do céu à altitude do Sol dada: ``(rótulo PT, chave i18n)``.

    Bandas (da mais clara para a mais escura): Dia (Sol acima do horizonte
    aparente), Crepúsculo Civil (−6° a −0,833°), Crepúsculo Náutico (−12° a
    −6°), Crepúsculo Astronómico (−18° a −12°) e Noite Astronómica (abaixo de
    −18°, céu suficientemente escuro para céu profundo). Exactamente num
    limiar conta a banda mais clara (``>=``), coerente com a janela escura
    (escuridão é Sol < −18° stricto; a −18° exacta ainda é crepúsculo
    astronómico, não noite).
    """
    if altitude_deg > SUN_UP_THRESHOLD:
        return SKY_STATE_KEYS["day"]
    if altitude_deg >= CIVIL_TWILIGHT_THRESHOLD:
        return SKY_STATE_KEYS["civil"]
    if altitude_deg >= NAUTICAL_TWILIGHT_THRESHOLD:
        return SKY_STATE_KEYS["nautical"]
    if altitude_deg >= ASTRO_DARKNESS_THRESHOLD:
        return SKY_STATE_KEYS["astronomical"]
    return SKY_STATE_KEYS["night"]


def hours_between(t1, t2) -> float:
    """Diferença em horas entre dois ``Time`` de Skyfield."""
    return float(t2 - t1) * 24.0


def altitude_of(body, observer, time_obj):
    """Devolve a altitude (graus) de um corpo para o observador.

    Aceita ``Time`` escalar (devolve ``float``/``np.float64``) ou vector de
    ``Time`` (devolve ``ndarray``), como exige o ``find_discrete`` do
    Skyfield — que avalia a função indicadora com vectores de instantes.
    """
    alt, _, _ = observer.at(time_obj).observe(body).apparent().altaz()
    return alt.degrees


def crossings(alt_func, t_start, t_end, threshold: float, step_minutes: float = 2.0) -> list:
    """Encontra os instantes em que ``alt_func`` cruza ``threshold`` no intervalo.

    Usa ``find_discrete`` do Skyfield com uma função indicadora vectorizada
    (True acima do limiar, False abaixo). ``alt_func`` deve aceitar escalares
    e arrays de ``Time``. Devolve uma lista de pares ``(Time, is_up)``,
    ordenada por instante, onde ``is_up`` indica cruzamento ascendente.
    """

    class _Indicator:
        """Função indicadora vectorizada com o passo de amostragem exigido."""

        def __init__(self) -> None:
            self.step_days = step_minutes / 1440.0

        def __call__(self, t):
            return alt_func(t) > threshold

    try:
        times, which = find_discrete(t_start, t_end, _Indicator())
    except Exception:
        logger.warning("Falha ao procurar cruzamentos de %.1f°.", threshold, exc_info=True)
        return []
    return list(zip(list(times), [bool(w) for w in which], strict=True))


def solar_dark_window(observer, t_start_dt: datetime, window_hours: float = 24.0) -> dict:
    """Calcula a janela escura (Sol < −18°) a partir do instante dado.

    ``t_start_dt`` pode ser UTC naive (assumido UTC) ou aware. A janela é
    procurada nas ``window_hours`` horas seguintes. Devolve
    ``{"start", "end", "hours"}`` com ``Time`` de Skyfield ou ``None``:
    ``start``/``end`` são ``None`` quando não há escuridão astronómica no
    período (verões de alta latitude), com ``hours`` a 0.0.
    """
    t_now_aware = t_start_dt if t_start_dt.tzinfo else t_start_dt.replace(tzinfo=UTC)
    t_start = ts.utc(
        t_now_aware.year,
        t_now_aware.month,
        t_now_aware.day,
        t_now_aware.hour,
        t_now_aware.minute,
    )
    t_end = t_start + timedelta(hours=window_hours)

    def sun_alt(t):
        return altitude_of(planets["sun"], observer, t)

    try:
        currently_dark = sun_alt(t_start) < ASTRO_DARKNESS_THRESHOLD
    except Exception:
        currently_dark = False

    crs = crossings(sun_alt, t_start, t_end, ASTRO_DARKNESS_THRESHOLD)
    up_crossings = [t for t, up in crs if up]
    down_crossings = [t for t, up in crs if not up]

    if currently_dark:
        start = t_start
        end = up_crossings[0] if up_crossings else None
    else:
        if not down_crossings:
            return {"start": None, "end": None, "hours": 0.0}
        start = down_crossings[0]
        later_ups = [t for t in up_crossings if t > start]
        end = later_ups[0] if later_ups else None

    hours = 0.0
    if start is not None and end is not None:
        hours = hours_between(start, end)
    return {"start": start, "end": end, "hours": round(hours, 2)}
