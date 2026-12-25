# SPDX-License-Identifier: GPL-2.0-only
"""Cálculo de seeing e transparência a partir dos dados meteorológicos.

Substitui os antigos stubs baseados apenas em nuvens/vento por modelos
baseados em factores meteorológicos reconhecidos:

  - **Seeing** (estabilidade atmosférica): dominado pelo vento em altitude
    (proxy da corrente de jacto, 120–180 m), com contributo menor do vento
    ao nível do solo (turbulência local). As nuvens não afectam o seeing —
    esse efeito pertence à transparência.
  - **Transparência** (quantidade de luz que atravessa a atmosfera):
    dominada pelas nuvens; afectada pela visibilidade horizontal (nevoeiro,
    bruma, aerossóis) e pela dispersão ponto de orvalho (risco de orvalho
    ou nevoeiro nas ópticas quando o ar está quase saturado).

As funções aceitam ``None`` em qualquer campo em falta (dados em cache
antigos ou API degradada) e degradam graciosamente: cada factor em falta
contribui com pena zero. Os rótulos devolvidos ("Bom"/"Médio"/"Pobre" e
"Excelente"/"Boa"/"Pobre") são os já usados na interface; as tabelas
``SEEING_KEYS``/``TRANSPARENCY_KEYS`` mapeiam cada rótulo para a chave i18n
correspondente, para a interface poder traduzir mantendo o rótulo PT como
fallback (caches antigos não trazem a chave).
"""

from __future__ import annotations

# Rótulos estáveis partilhados pela interface (JS e templates).
SEEING_GOOD = "Bom"
SEEING_FAIR = "Médio"
SEEING_POOR = "Pobre"
TRANSPARENCY_EXCELLENT = "Excelente"
TRANSPARENCY_GOOD = "Boa"
TRANSPARENCY_POOR = "Pobre"

# Rótulos do estado do céu na previsão horária (veredicto rápido de um
# olho só, complementar à barra de nuvens).
SKY_CLEAR = "Céu Limpo"
SKY_PARTLY = "Parcialmente Nublado"
SKY_OVERCAST = "Nublado"

# Rótulo → chave i18n (a interface traduz a chave quando disponível).
SEEING_KEYS: dict[str, str] = {
    SEEING_GOOD: "seeing_good",
    SEEING_FAIR: "seeing_average",
    SEEING_POOR: "seeing_poor",
}
TRANSPARENCY_KEYS: dict[str, str] = {
    TRANSPARENCY_EXCELLENT: "transparency_excellent",
    TRANSPARENCY_GOOD: "transparency_good",
    TRANSPARENCY_POOR: "transparency_poor",
}
SKY_KEYS: dict[str, str] = {
    SKY_CLEAR: "weather_sky_clear",
    SKY_PARTLY: "weather_sky_partly",
    SKY_OVERCAST: "weather_sky_overcast",
}


def sky_status(clouds: float | None) -> str | None:
    """Veredicto rápido do céu a partir da cobertura de nuvens (%).

    Três níveis (limiares alinhados com o resumo "Esta Noite": <20 propício,
    ≥70 encoberto): ``Céu Limpo``/``Parcialmente Nublado``/``Nublado``.
    Devolve ``None`` quando a nuvem não está disponível (cache antigo), para
    a coluna degradar graciosamente em vez de inventar um estado.
    """
    if clouds is None:
        return None
    if clouds < 20:
        return SKY_CLEAR
    if clouds < 70:
        return SKY_PARTLY
    return SKY_OVERCAST


def _ground_wind_penalty(speed: float | None) -> float:
    """Pena (pontos) do vento ao nível do solo (km/h), turbulência local.

    Escada: calmo (<10) → 0; ligeiro (10–20) → 8; moderado (20–30) → 18;
    forte (30–45) → 30; muito forte (>45) → 50. Com o peso de 0,5 aplicado
    em ``estimate_seeing``, o vento muito forte no solo chega sozinho a
    "Médio" — para "Pobre" é preciso vento em altitude.
    """
    if speed is None:
        return 0.0
    if speed < 10:
        return 0.0
    if speed < 20:
        return 8.0
    if speed < 30:
        return 18.0
    if speed < 45:
        return 30.0
    return 50.0


def _upper_wind_penalty(speed: float | None) -> float:
    """Pena (pontos) do vento em altitude (km/h), proxy da corrente de jacto.

    Escada mais severa que a do nível do solo, porque a turbulência superior
    é o factor dominante do seeing: (<15) → 0; (15–30) → 12; (30–50) → 25;
    (50–75) → 40; (>75) → 55.
    """
    if speed is None:
        return 0.0
    if speed < 15:
        return 0.0
    if speed < 30:
        return 12.0
    if speed < 50:
        return 25.0
    if speed < 75:
        return 40.0
    return 55.0


def _cloud_penalty(clouds: float | None) -> float:
    """Pena (pontos) da cobertura de nuvens (%): factor dominante da transparência."""
    if clouds is None:
        return 0.0
    if clouds < 10:
        return 0.0
    if clouds < 30:
        return 25.0
    if clouds < 60:
        return 50.0
    if clouds < 85:
        return 75.0
    return 95.0


def _visibility_penalty(visibility_m: float | None) -> float:
    """Pena (pontos) da visibilidade horizontal (metros): nevoeiro/bruma/aerossóis."""
    if visibility_m is None:
        return 0.0
    if visibility_m >= 20_000:
        return 0.0
    if visibility_m >= 10_000:
        return 8.0
    if visibility_m >= 5_000:
        return 18.0
    if visibility_m >= 2_000:
        return 30.0
    if visibility_m >= 1_000:
        return 45.0
    return 60.0


def _dew_penalty(temp: float | None, dew_point: float | None, humidity: float | None) -> float:
    """Pena (pontos) pelo risco de orvalho/nevoeiro nas ópticas.

    Dispersão ponto de orvalho (temperatura − ponto de orvalho) pequena
    indica ar quase saturado: formação provável de orvalho ou nevoeiro
    sobre superfícies frias (espelho, corrector). Humidade elevada agrava
    o risco mesmo com dispersão moderada.
    """
    if temp is None or dew_point is None:
        return 0.0
    spread = temp - dew_point
    if spread < 1.5:
        return 25.0
    if spread < 3.0:
        return 15.0
    if humidity is not None and humidity >= 90 and spread < 5.0:
        return 8.0
    return 0.0


def estimate_seeing(wind_10m: float | None, wind_upper: float | None = None) -> str:
    """Estima o seeing (estabilidade atmosférica): ``Bom``/``Médio``/``Pobre``.

    O vento em altitude (``wind_upper``, média de 120–180 m — proxy da
    corrente de jacto e da turbulência superior) tem peso total; o vento ao
    nível do solo (``wind_10m``) contribui com metade da pena (turbulência
    local sobre o local de observação). As nuvens não participam: afectam a
    transparência, não a estabilidade.
    """
    score = 100.0 - _upper_wind_penalty(wind_upper) - 0.5 * _ground_wind_penalty(wind_10m)
    if score >= 80.0:
        return SEEING_GOOD
    if score >= 55.0:
        return SEEING_FAIR
    return SEEING_POOR


def estimate_transparency(
    clouds: float | None = None,
    visibility_m: float | None = None,
    humidity: float | None = None,
    temp: float | None = None,
    dew_point: float | None = None,
) -> str:
    """Estima a transparência: ``Excelente``/``Boa``/``Pobre``.

    Combina nuvens (factor dominante), visibilidade horizontal (nevoeiro,
    bruma, aerossóis) e risco de orvalho (dispersão ponto de orvalho e
    humidade).
    """
    score = (
        100.0
        - _cloud_penalty(clouds)
        - _visibility_penalty(visibility_m)
        - _dew_penalty(temp, dew_point, humidity)
    )
    if score >= 80.0:
        return TRANSPARENCY_EXCELLENT
    if score >= 55.0:
        return TRANSPARENCY_GOOD
    return TRANSPARENCY_POOR


def average_upper_wind(wind_120m: float | None, wind_180m: float | None) -> float | None:
    """Média do vento em altitude (120/180 m) como proxy único da turbulência superior.

    Devolve ``None`` quando nenhum dos dois níveis está disponível (dados em
    cache antigos ou API degradada).
    """
    values = [v for v in (wind_120m, wind_180m) if v is not None]
    if not values:
        return None
    return sum(values) / len(values)
