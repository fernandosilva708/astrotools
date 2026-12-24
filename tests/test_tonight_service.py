# SPDX-License-Identifier: GPL-2.0-only
"""Testes das funções puras do serviço 'Esta Noite' (sem rede nem efemérides)."""

from datetime import UTC, datetime

from app.tonight.service import (
    _active_meteor_showers,
    _compass,
    _iss_magnitude,
    _moon_phase_name,
    _verdict,
)


def test_compass_points():
    assert _compass(0) == "N"
    assert _compass(45) == "NE"
    assert _compass(90) == "E"
    assert _compass(180) == "S"
    assert _compass(270) == "O"
    assert _compass(359) == "N"


def test_iss_magnitude_scales_with_distance():
    # Mais perto => mais brilhante (magnitude menor).
    assert _iss_magnitude(400) == -3.0
    near = _iss_magnitude(400)
    far = _iss_magnitude(800)
    assert near is not None and far is not None
    assert far > near
    assert _iss_magnitude(None) is None
    assert _iss_magnitude(0) is None


def test_moon_phase_names():
    assert _moon_phase_name(0.5) == "Lua Nova"
    assert _moon_phase_name(7.4) == "Quarto Crescente"
    assert _moon_phase_name(14.8) == "Lua Cheia"
    assert _moon_phase_name(22.0) == "Quarto Minguante"
    assert _moon_phase_name(29.0) == "Lua Nova"


def test_verdict_no_darkness_is_red():
    dark = {"start": None, "end": None, "hours": 0.0}
    verdict = _verdict(dark, {"avg_clouds": None}, {"illumination": None, "up_during_dark": False})
    assert verdict["level"] == "red"
    assert "Sem escuridão" in verdict["label"]


def test_verdict_clear_sky_is_green():
    dark = {"start": "a", "end": "b", "hours": 10.0}
    verdict = _verdict(dark, {"avg_clouds": 10}, {"illumination": 20, "up_during_dark": False})
    assert verdict["level"] == "green"


def test_verdict_cloudy_is_red():
    dark = {"start": "a", "end": "b", "hours": 10.0}
    verdict = _verdict(dark, {"avg_clouds": 90}, {"illumination": 20, "up_during_dark": False})
    assert verdict["level"] == "red"


def test_verdict_full_moon_up_demotes_green():
    dark = {"start": "a", "end": "b", "hours": 10.0}
    verdict = _verdict(dark, {"avg_clouds": 10}, {"illumination": 95, "up_during_dark": True})
    assert verdict["level"] == "yellow"


def test_active_meteor_showers_december():
    events = _active_meteor_showers(datetime(2026, 12, 22))
    names = {e["name"] for e in events}
    assert "Úrsidas" in names  # 17–26 Dez
    assert "Perseidas" not in names
    # Géminidas (4–17 Dez) já terminou a 22 Dez.
    assert "Géminidas" not in names


def test_active_meteor_showers_july():
    events = _active_meteor_showers(datetime(2026, 7, 20))
    names = {e["name"] for e in events}
    assert "Perseidas" in names  # 17 Jul – 24 Ago
    assert "Géminidas" not in names


def test_crossings_accepts_vectorized_times(app):
    """``find_discrete`` avalia a indicadora com vectores de ``Time``.

    Regressão: ``_altitude_of`` forçava ``float()``, o que rebentava quando
    o Skyfield passava um vector de instantes e a janela escura ficava vazia.
    """
    import numpy as np

    from app.ephemeris.service import ts
    from app.tonight.service import _crossings

    # Ciclo diário com fase conhecida: dois cruzamentos de 0° estritamente
    # interiores num intervalo de 24 horas (ascendente e descendente).
    def daily_alt(t):
        # Função que aceita escalar e vector (ufunc do numpy).
        return 45.0 * np.cos((t.tt - 2461397.0) * 2.0 * np.pi)

    with app.app_context():
        t0 = ts.utc(2026, 12, 22, 0, 0)
        t1 = t0 + 1.0
        crossings = _crossings(daily_alt, t0, t1, 0.0)

    assert len(crossings) >= 2
    ups = [up for _, up in crossings]
    assert True in ups and False in ups


def test_build_weather_summary_uses_quality_model():
    """seeing/transparência usam o modelo de ``app.weather.quality``.

    A segunda hora tem vento em altitude de 42,5 km/h (média 120/180 m) e
    80 % de nuvens: deve degradar para Médio/Pobre, ao contrário da primeira
    hora (calma e céu limpo → Bom/Excelente).
    """
    from datetime import timedelta

    from app.tonight.service import _build_weather_summary

    now = datetime.now(UTC)
    t1 = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
    t2 = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:00")
    weather = {
        "hourly": {
            "time": [t1, t2],
            "cloud_cover": [5, 80],
            "temperature_2m": [15, 15],
            "relative_humidity_2m": [60, 70],
            "wind_speed_10m": [5, 25],
            "wind_speed_120m": [10, 40],
            "wind_speed_180m": [12, 45],
            "visibility": [30_000, 20_000],
            "dew_point_2m": [8, 10],
        }
    }
    summary = _build_weather_summary(weather, UTC)
    assert len(summary["hourly"]) == 2
    first, second = summary["hourly"]
    assert first["seeing"] == "Bom"
    assert first["transparency"] == "Excelente"
    assert second["seeing"] == "Médio"
    assert second["transparency"] == "Pobre"
    assert summary["avg_clouds"] is not None
    assert summary["status"] == "Nuvens intermitentes"


def test_build_weather_summary_tolerates_legacy_cache():
    """Cache antigo sem os campos novos não rebenta; degrada graciosamente."""
    from datetime import timedelta

    from app.tonight.service import _build_weather_summary

    now = datetime.now(UTC)
    t1 = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
    weather = {
        "hourly": {
            "time": [t1],
            "cloud_cover": [5],
            "temperature_2m": [15],
            "relative_humidity_2m": [60],
            "wind_speed_10m": [7],
        }
    }
    summary = _build_weather_summary(weather, UTC)
    assert len(summary["hourly"]) == 1
    row = summary["hourly"][0]
    assert row["seeing"] == "Bom"
    assert row["transparency"] == "Excelente"


def test_build_weather_summary_without_data():
    """Sem dados meteorológicos o resumo fica em 'Sem dados'."""
    from app.tonight.service import _build_weather_summary

    summary = _build_weather_summary(None, UTC)
    assert summary["status"] == "Sem dados"
    assert summary["hourly"] == []
