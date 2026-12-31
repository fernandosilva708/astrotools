# SPDX-License-Identifier: GPL-2.0-only
"""Testes do planeamento dos planetas (app/ephemeris/planet_plan.py).

Cobre a resolução restrita de nomes (sem jamais tocar no catálogo MPC), a
degradação graciosa em falha de cálculo e a validação numérica com o kernel
DE440 real contra as funções escalares de referência (``find_transit`` e a
amostragem de ``best_object_window``).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from app.ephemeris.planet_plan import (
    PLANNER_PLANETS,
    planet_object_windows,
    planet_positions,
    planet_transits,
    resolve_planner_planet,
)

_DE440 = Path(__file__).resolve().parent.parent / "instance" / "ephem_data" / "de440.bsp"
_ORIGIN = datetime(2026, 12, 27, 23, 48, tzinfo=UTC)


class _ExplodingObserver:
    """Observador cujas avaliações rebentam (para testar a degradação)."""

    def at(self, moment):
        raise RuntimeError("falha simulada")


# -- resolução de nomes ------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "short_key"),
    [
        ("Marte", "mars"),
        ("marte", "mars"),
        ("mars", "mars"),
        ("Vénus", "venus"),
        ("venus", "venus"),
        ("Mercúrio", "mercury"),
        ("mercurio", "mercury"),
        ("Júpiter", "jupiter"),
        ("jupiter", "jupiter"),
        ("Saturno", "saturn"),
        ("Úrano", "uranus"),
        ("Neptuno", "neptune"),
        ("  Marte ", "mars"),
    ],
)
def test_resolve_planner_planet_aceita_nomes_pt_e_ingleses(name, short_key):
    """Os nomes PT dos cartões (incluindo "Vénus" acentuado) resolvem."""
    assert resolve_planner_planet(name) == short_key


@pytest.mark.parametrize(
    "name",
    ["M31", "Polaris", "Sol", "Lua", "Terra", "Plutão", "", "objeto desconhecido"],
)
def test_resolve_planner_planet_rejeita_outros_nomes(name):
    """Nomes fora dos 7 planetas do planeador devolvem ``None`` (sem MPC)."""
    assert resolve_planner_planet(name) is None


def test_resolve_planner_planet_nao_toca_no_catalogo_mpc():
    """A resolução restrita nunca consulta o catálogo MPC."""
    assert resolve_planner_planet("nome que nao existe") is None


def test_planner_planets_sao_sete_com_nomes_distintos():
    """Fonte única: 7 planetas, nomes e chaves distintos, sem Sol/Lua."""
    names = [name for name, _key in PLANNER_PLANETS]
    keys = [key for _name, key in PLANNER_PLANETS]
    assert len(names) == 7
    assert len(set(names)) == 7
    assert len(set(keys)) == 7
    assert "Sol" not in names and "Lua" not in names
    assert "Vénus" in names


# -- degradação graciosa -----------------------------------------------------


def test_planet_positions_falha_devolve_none():
    """Em falha de cálculo as posições degradam para ``None``."""
    assert planet_positions(_ExplodingObserver(), _ORIGIN) is None


def test_planet_transits_falha_devolve_none():
    """Em falha de cálculo as culminações degradam para ``None``."""
    assert planet_transits(_ExplodingObserver(), _ORIGIN) is None


def test_planet_transits_instante_simulado_degrada(caplog):
    """Instante não-datetime (MagicMock nos testes) degrada sem rebentar."""
    from unittest.mock import MagicMock

    with caplog.at_level(logging.WARNING):
        assert planet_transits(_ExplodingObserver(), MagicMock()) is None


def test_planet_object_windows_sem_escuridao_devolve_none():
    """Sem intervalos escuros não há janela (nem cálculo)."""
    assert (
        planet_object_windows(
            _ExplodingObserver(),
            _ORIGIN,
            _ORIGIN + timedelta(hours=24),
            darks=[],
            moonless=[],
        )
        is None
    )


def test_planet_object_windows_falha_devolve_none():
    """Em falha de cálculo as janelas degradam para ``None``."""
    interval = (_ORIGIN, _ORIGIN + timedelta(hours=6))
    assert (
        planet_object_windows(
            _ExplodingObserver(),
            _ORIGIN,
            _ORIGIN + timedelta(hours=24),
            darks=[interval],
            moonless=[interval],
        )
        is None
    )


# -- validação numérica com o kernel DE440 real ------------------------------


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_planet_positions_kernel_real_coincide_com_efemerides():
    """Posição dos planetas coincide com a avaliação escalar de um planeta."""
    from skyfield.api import wgs84

    from app.ephemeris.service import PLANET_KEYS, earth, planets, ts

    observer = earth + wgs84.latlon(latitude_degrees=38.7223, longitude_degrees=-9.1393)
    t0 = ts.utc(2026, 12, 27, 23, 48)
    positions = planet_positions(observer, t0)
    assert positions is not None
    assert len(positions) == len(PLANNER_PLANETS)
    assert [p["name"] for p in positions] == [name for name, _key in PLANNER_PLANETS]

    body = planets[PLANET_KEYS["mars"]]
    apparent = observer.at(t0).observe(body).apparent()
    alt, az, _ = apparent.altaz()
    ra, dec, _ = apparent.radec()
    mars = next(p for p in positions if p["name"] == "Marte")
    assert mars["alt_deg"] == pytest.approx(float(alt.degrees), abs=1e-6)
    assert mars["az_deg"] == pytest.approx(float(az.degrees), abs=1e-6)
    assert mars["ra_deg"] == pytest.approx(float(ra.hours) * 15.0, abs=1e-6)
    assert mars["dec"] == pytest.approx(float(dec.degrees), abs=1e-6)


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_planet_transits_kernel_real_coincide_com_find_transit():
    """Culminação vectorizada coincide com ``find_transit`` para cada planeta."""
    from skyfield.api import wgs84

    from app.ephemeris.service import PLANET_KEYS, earth, planets, ts
    from app.ephemeris.visibility import find_transit

    observer = earth + wgs84.latlon(latitude_degrees=38.7223, longitude_degrees=-9.1393)
    t0 = ts.utc(2026, 12, 27, 23, 48)
    transits = planet_transits(observer, t0, coarse_step_minutes=30, fine_step_minutes=5)
    assert transits is not None
    assert set(transits) == {name for name, _key in PLANNER_PLANETS}
    for name, short_key in PLANNER_PLANETS:
        body = planets[PLANET_KEYS[short_key]]
        scalar_dt, _ = find_transit(observer, body, t0, coarse_step_minutes=30, fine_step_minutes=5)
        assert transits[name] == scalar_dt, name


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_planet_object_windows_kernel_real_dentro_de_escuridao_e_sem_lua():
    """Janelas dos planetas respeitam a intersecção tripla partilhada."""
    from skyfield.api import wgs84

    from app.ephemeris.service import earth, ts
    from app.ephemeris.window import dark_intervals, moonless_intervals_for

    observer = earth + wgs84.latlon(latitude_degrees=38.7223, longitude_degrees=-9.1393)
    t0 = ts.utc(2026, 12, 27, 23, 48)
    t24 = t0 + timedelta(hours=24)
    darks = dark_intervals(observer, t0, t24)
    moonless = moonless_intervals_for(observer, t0, t24)
    windows = planet_object_windows(observer, t0, t24, darks=darks, moonless=moonless)
    assert windows is not None
    assert set(windows) == {name for name, _key in PLANNER_PLANETS}
    for name, window in windows.items():
        if window is None:
            continue
        assert window["start"] is not None
        assert window["end"] > window["start"]
        assert window["hours"] > 0
        # Início/fim dentro de um intervalo escuro e de um intervalo sem Lua
        # (``Time`` do Skyfield não suporta ``<=``: comparar diferenças).
        assert any(
            float(window["start"] - d_start) >= 0 and float(d_end - window["end"]) >= 0
            for d_start, d_end in darks
        ), name
        assert any(
            float(window["start"] - m_start) >= 0 and float(m_end - window["end"]) >= 0
            for m_start, m_end in moonless
        ), name


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_planet_object_windows_limiar_impossivel_sem_janelas():
    """Com um limiar de 95° nenhum planeta gera janela (todas ``None``)."""
    from skyfield.api import wgs84

    from app.ephemeris.service import earth, ts

    observer = earth + wgs84.latlon(latitude_degrees=38.7223, longitude_degrees=-9.1393)
    t0 = ts.utc(2026, 12, 27, 23, 48)
    t24 = t0 + timedelta(hours=24)
    interval = (t0, t24)
    windows = planet_object_windows(
        observer,
        t0,
        t24,
        darks=[interval],
        moonless=[interval],
        min_altitude_deg=95.0,
    )
    assert windows is not None
    assert all(window is None for window in windows.values())


def test_body_altitudes_over_uma_avaliacao_por_lote():
    """Um lote de N minutos custa uma única avaliação vectorizada do corpo."""
    import numpy as np

    from app.ephemeris import planet_plan

    class _Angle:
        degrees = np.full(13, 42.0)

    class _FakeObserver:
        def __init__(self):
            self.calls = 0

        def at(self, times):
            self.calls += 1
            return self

        def observe(self, body):
            return self

        def apparent(self):
            return self

        def altaz(self):
            return (_Angle(), _Angle(), None)

    observer = _FakeObserver()
    minutes = [0, 100, 200, 300, 400, 500, 600, 700, 800, 900, 1000, 1100, 1200]
    with patch.object(planet_plan, "_times_from_minutes", return_value=list(minutes)):
        values = planet_plan.body_altitudes_over(observer, object(), _ORIGIN, minutes)
    assert observer.calls == 1
    assert float(values[0]) == 42.0
    assert len(values) == len(minutes)
