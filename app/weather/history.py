# SPDX-License-Identifier: GPL-2.0-only
"""Condições meteorológicas históricas no instante de uma observação.

A API de previsão (``api.open-meteo.com/v1/forecast``) só cobre o futuro
próximo; o diário de observações regista o que aconteceu em noites passadas.
A API Archive (``archive-api.open-meteo.com/v1/archive``) fornece dados
históricos por hora, com um atraso de publicação de cerca de 5 dias —
observações dentro dessa janela ficam simplesmente sem secção meteorológica
(degradação graciosa, nunca um erro na página).

Os resultados são armazenados em cache persistente (``ExternalCacheService``)
porque os dados do Archive são estáveis uma vez publicados: uma data já
publicada não muda, pelo que o TTL é longo (30 dias) e o pedido à API só
acontece na primeira consulta dessa data/localização.
"""

import logging
from datetime import UTC, datetime

from app.jobs import ExternalCacheService
from app.utils import safe_get

logger = logging.getLogger(__name__)

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

# Os dados do Archive são imutáveis após publicação; 30 dias de cache evitam
# repetir pedidos para o mesmo dia/localização sem risco de staleness.
HISTORY_CACHE_TTL_SECONDS = 30 * 24 * 3600

# Variáveis horárias pedidas à API (mesmas unidades da página meteorológica:
# °C, %, km/h — as chaves i18n ``weather_*`` são reutilizadas no template).
_HOURLY_VARS = "cloud_cover,temperature_2m,wind_speed_10m,relative_humidity_2m"


def fetch_observation_weather(observed_at: datetime | None, lat: float, lon: float) -> dict | None:
    """Devolve as condições no instante da observação, ou ``None`` se indisponíveis.

    ``observed_at`` segue a convenção do diário: UTC ingénuo. A escolha da
    hora horária é a mais próxima do instante observado; qualquer falha
    (rede, API, dados em falta) devolve ``None`` — a página degrada sem a
    secção meteorológica.
    """
    if observed_at is None:
        return None

    dt_utc = (
        observed_at.replace(tzinfo=UTC)
        if observed_at.tzinfo is None
        else observed_at.astimezone(UTC)
    )
    date_str = dt_utc.strftime("%Y-%m-%d")
    cache_key = f"weather_hist:{lat:.3f}:{lon:.3f}:{date_str}"

    try:
        cached = ExternalCacheService.get(cache_key)
        if isinstance(cached, dict) and "hourly" in cached:
            return _extract(cached, dt_utc)

        resp = safe_get(
            ARCHIVE_URL,
            params={
                "latitude": lat,
                "longitude": lon,
                "start_date": date_str,
                "end_date": date_str,
                "hourly": _HOURLY_VARS,
                "timezone": "UTC",
            },
        )
        data = resp.json()
        if not isinstance(data, dict) or "hourly" not in data:
            logger.warning("Resposta inesperada do Archive para %s.", cache_key)
            return None
        ExternalCacheService.set(cache_key, data, ttl_seconds=HISTORY_CACHE_TTL_SECONDS)
        return _extract(data, dt_utc)
    except Exception:
        # Sem internet, API em manutenção ou dados ainda não publicados:
        # a secção meteorológica é omitida, nunca rebenta a página.
        logger.warning("Falha ao obter condições históricas para %s.", cache_key, exc_info=True)
        return None


def _extract(data: dict, dt_utc: datetime) -> dict | None:
    """Extrai do payload horário o instante mais próximo do observado."""
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    if not times:
        return None

    # A API devolve os instantes como strings ISO ("2026-12-20T23:00").
    # Escolhe a hora com menor diferença ao instante observado.
    best_index = 0
    best_delta = None
    for i, raw in enumerate(times):
        try:
            moment = datetime.fromisoformat(raw).replace(tzinfo=UTC)
        except (TypeError, ValueError):
            continue
        delta = abs((moment - dt_utc).total_seconds())
        if best_delta is None or delta < best_delta:
            best_delta = delta
            best_index = i

    def _first(var: str):
        values = hourly.get(var) or []
        if best_index >= len(values):
            return None
        return values[best_index]

    temperature = _first("temperature_2m")
    clouds = _first("cloud_cover")
    wind = _first("wind_speed_10m")
    humidity = _first("relative_humidity_2m")
    if temperature is None and clouds is None:
        return None

    return {
        "temperature": round(temperature, 1) if temperature is not None else None,
        "clouds": round(clouds) if clouds is not None else None,
        "wind": round(wind, 1) if wind is not None else None,
        "humidity": round(humidity) if humidity is not None else None,
    }
