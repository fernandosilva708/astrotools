# SPDX-License-Identifier: GPL-2.0-only
"""Testes do caminho vectorizado do painel "Esta Noite" (alvos).

O painel avaliova ~117 alvos em ~50 instantes (≈5800 avaliações escalares);
a versão em lote usa uma pilha de ``Star`` (uma avaliação por instante) e um
vector de instantes por planeta. Estes testes garantem a equivalência
numérica com o caminho escalar e a degradação graciosa.
"""

from __future__ import annotations

from datetime import UTC, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.ephemeris.catalog_plan import catalog_altitude_series, catalog_altitudes

_DE440 = Path(__file__).resolve().parent.parent / "instance" / "ephem_data" / "de440.bsp"


class _FakeAltAz(tuple):
    def __new__(cls, alt_deg, az_deg=0.0):
        return super().__new__(
            cls,
            (SimpleNamespace(degrees=alt_deg), SimpleNamespace(degrees=az_deg), None),
        )


class _FakeObserver:
    """Observador simulado que devolve altitude escalar para qualquer corpo."""

    def __init__(self, alt_deg=45.0, az_deg=120.0):
        self._alt = alt_deg
        self._az = az_deg
        self.calls = 0

    def at(self, moment):
        observer = self

        class _At:
            def observe(self, body):
                observer.calls += 1

                class _Obs:
                    def apparent(self):
                        return self

                    def altaz(self):
                        return _FakeAltAz(observer._alt, observer._az)

                return _Obs()

        return _At()


class _ExplodingObserver:
    def at(self, moment):
        raise RuntimeError("falha simulada")


def test_catalog_altitudes_sem_objetos_devolve_arrays_vazios():
    alts, azs = catalog_altitudes(_FakeObserver(), [], object())
    assert alts is not None and azs is not None
    assert len(alts) == 0 and len(azs) == 0


def test_catalog_altitudes_falha_devolve_none():
    alts, azs = catalog_altitudes(_ExplodingObserver(), [{"ra": 1.0, "dec": 2.0}], object())
    assert alts is None and azs is None


def test_catalog_altitude_series_expande_escalar_e_usa_uma_avaliacao_por_instante():
    """Pilha + observador simulado: matriz (instantes × objetos), 1 chamada/instante."""
    observer = _FakeObserver(alt_deg=33.0)
    objects = [{"name": f"M{i}", "ra": 1.0 + i, "dec": 10.0} for i in range(5)]
    moments = [object() for _ in range(4)]
    series = catalog_altitude_series(observer, objects, moments)
    assert series is not None
    assert series.shape == (4, 5)
    assert np.allclose(series, 33.0)
    # 4 instantes × 1 avaliação empilhada (não 4×5 escalares).
    assert observer.calls == 4


def test_catalog_altitude_series_sem_objetos_ou_instantes(tmp_path):
    sem_objetos = catalog_altitude_series(_FakeObserver(), [], [object()])
    sem_instantes = catalog_altitude_series(_FakeObserver(), [{"ra": 1.0, "dec": 2.0}], [])
    assert sem_objetos is not None and sem_objetos.shape == (1, 0)
    assert sem_instantes is not None and sem_instantes.shape == (0, 1)


def test_catalog_altitude_series_falha_devolve_none():
    series = catalog_altitude_series(_ExplodingObserver(), [{"ra": 1.0, "dec": 2.0}], [object()])
    assert series is None


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_catalog_altitude_series_kernel_real_coincide_com_escalar():
    from skyfield.api import Star, wgs84

    from app.ephemeris.service import earth, ts

    observer = earth + wgs84.latlon(latitude_degrees=38.7223, longitude_degrees=-9.1393)
    objects = [
        {"name": "M31", "ra": 0.712, "dec": 41.269},
        {"name": "M42", "ra": 5.588, "dec": -5.391},
        {"name": "Polaris", "ra": 2.530, "dec": 89.264},
    ]
    t0 = ts.utc(2026, 12, 27, 23, 48)
    moments = [t0 + timedelta(minutes=15 * i) for i in range(4)]
    series = catalog_altitude_series(observer, objects, moments)
    assert series is not None
    assert series.shape == (4, 3)
    for row, moment in enumerate(moments):
        for col, obj in enumerate(objects):
            star = Star(ra_hours=obj["ra"], dec_degrees=obj["dec"])
            alt, _, _ = observer.at(moment).observe(star).apparent().altaz()
            assert series[row, col] == pytest.approx(float(alt.degrees), abs=1e-6)


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_build_targets_batch_kernel_real_coincide_com_escalar(app):
    from skyfield.api import wgs84

    from app.catalog import PLANET_TARGETS
    from app.ephemeris.service import earth, planets, ts
    from app.tonight.service import _build_targets_batch, _sample_target_curve

    observer = earth + wgs84.latlon(latitude_degrees=38.7223, longitude_degrees=-9.1393)
    now = ts.utc(2026, 12, 27, 23, 48)
    t_end = now + timedelta(hours=6)
    planet_specs = [(name, planets[key], None, None) for name, key in PLANET_TARGETS[:2]]
    star_specs = [
        ("M31", 0.712, 41.269, 3.4, 178.0),
        ("M42", 5.588, -5.391, 4.0, 85.0),
        ("M13", 16.695, 36.460, 5.8, 20.0),
    ]
    batch = _build_targets_batch(observer, now, t_end, UTC, planet_specs, star_specs, now)
    assert batch is not None
    bmap = {t["name"]: t for t in batch}
    assert set(bmap) == {n for n, *_ in planet_specs} | {n for n, *_ in star_specs}

    from skyfield.api import Star

    for name, ra, dec, _magnitude, _size in star_specs:
        star = Star(ra_hours=ra, dec_degrees=dec)
        alt_now, az_now, _ = observer.at(now).observe(star).apparent().altaz()
        max_alt, best_time, chart = _sample_target_curve(star, observer, now, t_end)
        entry = bmap[name]
        assert entry["alt_now"] == pytest.approx(round(float(alt_now.degrees), 1), abs=0.05)
        assert entry["az_now"] == pytest.approx(round(float(az_now.degrees), 1), abs=0.05)
        assert entry["max_alt"] == pytest.approx(round(float(max_alt), 1), abs=0.05)
        assert [p[0] for p in entry["chart"]] == [p[0] for p in chart]
        assert max(abs(a[1] - b[1]) for a, b in zip(entry["chart"], chart, strict=True)) <= 0.1

    for name, body, _magnitude, _size in planet_specs:
        alt_now, az_now, _ = observer.at(now).observe(body).apparent().altaz()
        max_alt, _best, chart = _sample_target_curve(body, observer, now, t_end)
        entry = bmap[name]
        assert entry["alt_now"] == pytest.approx(round(float(alt_now.degrees), 1), abs=0.05)
        assert entry["az_now"] == pytest.approx(round(float(az_now.degrees), 1), abs=0.05)
        assert entry["max_alt"] == pytest.approx(round(float(max_alt), 1), abs=0.05)
        assert max(abs(a[1] - b[1]) for a, b in zip(entry["chart"], chart, strict=True)) <= 0.1
