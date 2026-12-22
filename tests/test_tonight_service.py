# SPDX-License-Identifier: GPL-2.0-only
"""Testes das funções puras do serviço 'Esta Noite' (sem rede nem efemérides)."""

from datetime import datetime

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
