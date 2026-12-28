# SPDX-License-Identifier: GPL-2.0-only
"""Altitude do alvo registado (RA/Dec) num instantâneo histórico.

Os detalhes do diário e da galeria guardam as coordenadas do alvo após o
plate solving; este módulo avalia a qualidade óptica desse alvo no instante
da observação/captura: a altitude (quanto de atmosfera resta para atravessar)
e a masa de aire (espessura óptica da coluna atmosférica, Kasten & Young).
Completa o registo histórico (fase e posição da Lua, nascer/pôr lunar e
meteorologia) com a condição do próprio alvo nesse momento.
"""

from __future__ import annotations

import logging
from datetime import datetime

from app.ephemeris.airmass import airmass

logger = logging.getLogger(__name__)


def target_altitude_at(
    moment: datetime,
    latitude: float,
    longitude: float,
    ra_deg: float,
    dec_deg: float,
) -> tuple[float, float | None] | None:
    """Altitude (graus) e masa de aire do alvo num instantâneo UTC naive.

    As coordenadas são graus decimais — a mesma unidade guardada na base de
    dados após o plate solving. O alvo é materializado como ``Star`` fixa na
    direcção RA/Dec, a mesma convenção que o serviço usa para estrelas e para
    o catálogo estático (M31/M42/M45), e avaliado com
    ``observe().apparent().altaz()``, pelo que os valores coincidem com os do
    cálculo de efemérides do mesmo objecto (validado com o kernel DE440
    real: M42 a 45,8052° desde Lisboa em 28/12/2026 23:30 UTC, igual à rota
    ``/ephemeris/calculate``).

    Devolve ``(altitude, airmass)``; ``airmass`` é ``None`` quando o alvo
    está abaixo do horizonte (a fórmula de Kasten & Young não vale lá — o
    chamador omite a linha). Sem kernel DE440 ou em falha de cálculo devolve
    ``None`` para o chamador omitir as linhas sem rebentar a página
    (degradação graciosa, mesmo padrão de ``moon_altaz_at``). O import de
    ``app.ephemeris.service`` é lazy para este módulo não depender do
    carregamento do kernel.
    """
    try:
        from skyfield.api import Star, wgs84

        from app.ephemeris import service

        observer = service.earth + wgs84.latlon(
            latitude_degrees=latitude,
            longitude_degrees=longitude,
        )
        t = service.ts.utc(
            moment.year,
            moment.month,
            moment.day,
            moment.hour,
            moment.minute,
        )
        star = Star(ra_hours=ra_deg / 15.0, dec_degrees=dec_deg)
        alt, _az, _dist = observer.at(t).observe(star).apparent().altaz()
        altitude = float(alt.degrees)
        return altitude, airmass(altitude)
    except Exception:
        logger.debug("Altitude do alvo indisponível (sem kernel DE440 ou falha de cálculo).")
        return None
