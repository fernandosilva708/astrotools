# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos cálculos de seeing e transparência (``app/weather/quality.py``).

Verifica a escada de penas de cada factor, a degradação graciosa com dados
em falta e a monotonicidade (vento/nuvens piores nunca melhoram o rótulo).
"""

from app.weather.quality import (
    SEEING_FAIR,
    SEEING_GOOD,
    SEEING_KEYS,
    SEEING_POOR,
    SKY_CLEAR,
    SKY_KEYS,
    SKY_OVERCAST,
    SKY_PARTLY,
    TRANSPARENCY_EXCELLENT,
    TRANSPARENCY_GOOD,
    TRANSPARENCY_KEYS,
    TRANSPARENCY_POOR,
    average_upper_wind,
    estimate_seeing,
    estimate_transparency,
    sky_status,
)

# Ordem de qualidade (índice menor = melhor) para testes de monotonicidade.
_SEEING_ORDER = {SEEING_GOOD: 0, SEEING_FAIR: 1, SEEING_POOR: 2}
_TRANSPARENCY_ORDER = {TRANSPARENCY_EXCELLENT: 0, TRANSPARENCY_GOOD: 1, TRANSPARENCY_POOR: 2}


def test_seeing_calm_wind_is_good():
    """Vento calmo ao nível do solo e sem vento em altitude → Bom."""
    assert estimate_seeing(5.0) == SEEING_GOOD
    assert estimate_seeing(9.9) == SEEING_GOOD


def test_seeing_strong_upper_wind_is_poor():
    """Vento forte em altitude (proxy da corrente de jacto) degrada o seeing."""
    assert estimate_seeing(25.0, 80.0) == SEEING_POOR
    assert estimate_seeing(5.0, 100.0) == SEEING_POOR


def test_seeing_moderate_conditions():
    """Vento moderado em altitude + vento ligeiro no solo → Médio."""
    assert estimate_seeing(15.0, 35.0) == SEEING_FAIR


def test_seeing_ground_wind_alone_only_mediocre():
    """Vento muito forte só ao nível do solo chega a Médio; Pobre exige altitude."""
    assert estimate_seeing(50.0) == SEEING_FAIR
    assert estimate_seeing(100.0) == SEEING_FAIR


def test_seeing_missing_data_degrades_to_good():
    """Sem dados de vento (cache antigo) o seeing degrada para Bom, sem falhar."""
    assert estimate_seeing(None) == SEEING_GOOD
    assert estimate_seeing(None, None) == SEEING_GOOD


def test_seeing_is_monotonic_in_upper_wind():
    """Aumentar o vento em altitude nunca melhora o rótulo."""
    previous = _SEEING_ORDER[SEEING_GOOD]
    for speed in (0, 10, 20, 30, 40, 60, 80, 100, 150):
        label = estimate_seeing(5.0, float(speed))
        rank = _SEEING_ORDER[label]
        assert rank >= previous
        previous = rank


def test_transparency_clear_sky_is_excellent():
    """Céu limpo, boa visibilidade e dispersão grande → Excelente."""
    assert estimate_transparency(5.0, 30_000.0, 60.0, 15.0, 8.0) == TRANSPARENCY_EXCELLENT


def test_transparency_cloudy_is_poor():
    """Céu encoberto degrada a transparência para Pobre."""
    assert estimate_transparency(70.0, 30_000.0, 70.0, 15.0, 8.0) == TRANSPARENCY_POOR
    assert estimate_transparency(95.0) == TRANSPARENCY_POOR


def test_transparency_fog_is_poor():
    """Nevoeiro (visibilidade baixa) com dispersão pequena → Pobre."""
    assert estimate_transparency(10.0, 800.0, 95.0, 5.0, 4.8) == TRANSPARENCY_POOR


def test_transparency_dew_risk_downgrades_excellent():
    """Dispersão ponto de orvalho < 1.5 °C rebaixa Excelente → Boa."""
    assert estimate_transparency(5.0, 30_000.0, 80.0, 10.0, 9.5) == TRANSPARENCY_GOOD


def test_transparency_humidity_aggravates():
    """Humidade ≥ 90 % com dispersão moderada acrescenta pena."""
    with_dew = estimate_transparency(5.0, 30_000.0, 92.0, 12.0, 8.0)
    dry = estimate_transparency(5.0, 30_000.0, 50.0, 12.0, 8.0)
    assert _TRANSPARENCY_ORDER[with_dew] >= _TRANSPARENCY_ORDER[dry]


def test_transparency_missing_data_degrades_gracefully():
    """Todos os campos em falta não rebentam e degradam para Excelente."""
    assert estimate_transparency() == TRANSPARENCY_EXCELLENT
    assert estimate_transparency(None, None, None, None, None) == TRANSPARENCY_EXCELLENT


def test_transparency_is_monotonic_in_clouds():
    """Aumentar as nuvens nunca melhora o rótulo de transparência."""
    previous = _TRANSPARENCY_ORDER[TRANSPARENCY_EXCELLENT]
    for cover in (0, 15, 40, 70, 90, 100):
        label = estimate_transparency(float(cover), 30_000.0, 50.0, 15.0, 8.0)
        rank = _TRANSPARENCY_ORDER[label]
        assert rank >= previous
        previous = rank


def test_average_upper_wind():
    """Média de 120/180 m; tolera um nível em falta e devolve None sem dados."""
    assert average_upper_wind(20.0, 30.0) == 25.0
    assert average_upper_wind(None, 30.0) == 30.0
    assert average_upper_wind(20.0, None) == 20.0
    assert average_upper_wind(None, None) is None


def test_visibility_penalty_ladder():
    """A pena de visibilidade percorre todos os degraus da escada."""
    from app.weather.quality import _visibility_penalty

    assert _visibility_penalty(None) == 0.0
    assert _visibility_penalty(25_000) == 0.0
    assert _visibility_penalty(15_000) == 8.0
    assert _visibility_penalty(7_000) == 18.0
    assert _visibility_penalty(3_000) == 30.0
    assert _visibility_penalty(1_500) == 45.0
    assert _visibility_penalty(200) == 60.0


def test_dew_penalty_spread_intermedio():
    """Dispersão de 1,5–3 °C contribui com pena intermédia (15 pontos)."""
    from app.weather.quality import _dew_penalty

    assert _dew_penalty(10.0, 8.0, 50.0) == 15.0  # dispersão 2.0
    assert _dew_penalty(10.0, 8.6, 50.0) == 25.0  # dispersão 1.4 (< 1.5)
    assert _dew_penalty(10.0, 6.0, 50.0) == 0.0  # dispersão 4.0, humidade baixa


def test_quality_label_keys_mapping_is_complete():
    """Cada rótulo devolvido por ``estimate_seeing``/``estimate_transparency``/``sky_status`` tem chave i18n.

    As funções só devolvem as constantes ``SEEING_*``/``TRANSPARENCY_*``/
    ``SKY_*``; se alguém adicionar um rótulo novo sem o registar em
    ``SEEING_KEYS``/``TRANSPARENCY_KEYS``/``SKY_KEYS``, a interface deixaria de
    o conseguir traduzir (o ``.get()`` devolvia ``None`` e o rótulo PT ficava
    por traduzir). Este teste falha nesse caso, garantindo que o mapeamento
    rótulo→chave está completo.
    """
    seeing_labels = {SEEING_GOOD, SEEING_FAIR, SEEING_POOR}
    transparency_labels = {TRANSPARENCY_EXCELLENT, TRANSPARENCY_GOOD, TRANSPARENCY_POOR}
    sky_labels = {SKY_CLEAR, SKY_PARTLY, SKY_OVERCAST}

    assert set(SEEING_KEYS) == seeing_labels, (
        f"SEEING_KEYS não cobre todos os rótulos: faltam {seeing_labels - set(SEEING_KEYS)}, "
        f"sobram {set(SEEING_KEYS) - seeing_labels}"
    )
    assert set(TRANSPARENCY_KEYS) == transparency_labels, (
        f"TRANSPARENCY_KEYS não cobre todos os rótulos: faltam "
        f"{transparency_labels - set(TRANSPARENCY_KEYS)}, sobram {set(TRANSPARENCY_KEYS) - transparency_labels}"
    )
    assert set(SKY_KEYS) == sky_labels, (
        f"SKY_KEYS não cobre todos os rótulos: faltam {sky_labels - set(SKY_KEYS)}, "
        f"sobram {set(SKY_KEYS) - sky_labels}"
    )
    # Cada chave mapeada é uma string não vazia (formato de chave i18n).
    for key in (
        list(SEEING_KEYS.values()) + list(TRANSPARENCY_KEYS.values()) + list(SKY_KEYS.values())
    ):
        assert isinstance(key, str) and key, f"chave i18n inválida: {key!r}"


def test_sky_status_levels():
    """``sky_status`` dá três níveis coerentes com o resumo "Esta Noite"."""
    assert sky_status(0) == SKY_CLEAR
    assert sky_status(19) == SKY_CLEAR  # limiar < 20
    assert sky_status(20) == SKY_PARTLY
    assert sky_status(69) == SKY_PARTLY
    assert sky_status(70) == SKY_OVERCAST
    assert sky_status(100) == SKY_OVERCAST


def test_sky_status_missing_data_degrades_to_none():
    """Sem dados de nuvens (cache antigo) não se inventa um estado."""
    assert sky_status(None) is None
