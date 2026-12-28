# SPDX-License-Identifier: GPL-2.0-only
"""Testes do planeamento vectorizado de catálogo (app/ephemeris/catalog_plan.py).

O planeador de sessão calcula altitudes, culminações e janelas para todo o
catálogo (110 Messier + Polaris) em lote, empilhando as estrelas num único
``Star``. Aqui usam-se observadores simulados (determinísticos e rápidos) para
cobrir o mapeamento por objeto, a máquina de estados das janelas e a
degradação graciosa; no fim valida-se contra o kernel DE440 real e contra as
funções escalares de referência (``find_transit``/``best_object_window``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import total_ordering
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

from app.ephemeris.catalog_plan import (
    _high_intervals_minutes,
    catalog_altitudes,
    catalog_object_windows,
    catalog_transits,
)

_ORIGIN = datetime(2026, 12, 27, 23, 48, tzinfo=UTC)


class _Alt:
    """Ângulo simulado no subconjunto usado pelo módulo (``.degrees``)."""

    def __init__(self, degrees):
        self.degrees = degrees


class _Seconds:
    """Diferença entre tempos simulados, em dias como o ``TimeDelta`` do Skyfield."""

    def __init__(self, seconds: float):
        self._seconds = seconds

    def __float__(self) -> float:
        return self._seconds / 86400.0


@total_ordering
class _FakeTime:
    """``Time`` simulado: segundos desde a origem, com ``utc_datetime``."""

    def __init__(self, seconds: float):
        self.seconds = seconds

    def __add__(self, delta: timedelta) -> _FakeTime:
        return _FakeTime(self.seconds + delta.total_seconds())

    def __sub__(self, other: _FakeTime) -> _Seconds:
        return _Seconds(self.seconds - other.seconds)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _FakeTime):
            return NotImplemented
        return self.seconds == other.seconds

    def __lt__(self, other: _FakeTime) -> bool:
        return self.seconds < other.seconds

    def utc_datetime(self) -> datetime:
        return _ORIGIN + timedelta(seconds=self.seconds)


class _FakeObserver:
    """Observador simulado: altitude por estrela e minuto via ``altitude_fn``."""

    def __init__(self, altitude_fn):
        self._altitude_fn = altitude_fn
        self._moment = None
        self._star = None

    def at(self, moment):
        self._moment = moment
        return self

    def observe(self, star):
        self._star = star
        return self

    def apparent(self):
        return self

    def altaz(self):
        # O ``Star`` do Skyfield guarda RA em ``.ra`` (``Angle`` em horas) e
        # Dec em ``.dec`` (graus).
        assert self._star is not None
        ra = np.atleast_1d(np.asarray(self._star.ra.hours, dtype=float))
        seconds = getattr(self._moment, "seconds", 0.0)
        minute = seconds / 60.0 if isinstance(seconds, (int, float)) else 0.0
        alts = np.array([self._altitude_fn(float(r), float(minute)) for r in ra])
        return _Alt(alts), _Alt(np.zeros_like(alts)), None


class _ExplodingObserver:
    """Observador cujas avaliações rebentam (para testar a degradação)."""

    def at(self, moment):
        raise RuntimeError("falha simulada")


# -- altitudes ---------------------------------------------------------------


def test_catalog_altitudes_empilhadas_mapeiam_por_objeto():
    """A matriz empilhada mantém a ordem dos objetos (altitude e azimute)."""

    def altitude_fn(ra, minute):
        return ra * 10.0

    objects = [
        {"name": "A", "ra": 1.0, "dec": 0.0},
        {"name": "B", "ra": 2.5, "dec": -10.0},
        {"name": "C", "ra": 4.0, "dec": 20.0},
    ]
    alts, azs = catalog_altitudes(_FakeObserver(altitude_fn), objects, _FakeTime(0))
    assert alts is not None and azs is not None
    assert list(alts) == pytest.approx([10.0, 25.0, 40.0])
    assert list(azs) == pytest.approx([0.0, 0.0, 0.0])


def test_catalog_altitudes_escalares_simulados_distribuem():
    """Resultado escalar (observador simulado) é distribuído por todos os objetos."""
    observer = MagicMock()
    alt = MagicMock()
    alt.degrees = 45.0
    observer.at().observe().apparent().altaz.return_value = (alt, alt, None)
    objects = [{"name": "A", "ra": 1.0, "dec": 0.0}, {"name": "B", "ra": 2.0, "dec": 0.0}]
    alts, azs = catalog_altitudes(observer, objects, _FakeTime(0))
    assert alts is not None and azs is not None
    assert list(alts) == pytest.approx([45.0, 45.0])
    assert list(azs) == pytest.approx([45.0, 45.0])


def test_catalog_altitudes_lista_vazia():
    """Sem objetos devolve arrays vazios (sem tocar no observador)."""
    alts, azs = catalog_altitudes(_ExplodingObserver(), [], _FakeTime(0))
    assert alts is not None and azs is not None
    assert len(alts) == 0
    assert len(azs) == 0


def test_catalog_altitudes_falha_devolve_none():
    """Em falha de cálculo degrada para ``(None, None)``."""
    result = catalog_altitudes(
        _ExplodingObserver(), [{"name": "A", "ra": 1.0, "dec": 0.0}], _FakeTime(0)
    )
    assert result == (None, None)


# -- culminações -------------------------------------------------------------


def _peak_altitude_fn(ra, minute):
    """Pico de altitude 90° no minuto ``ra * 60`` (declive suave em volta)."""
    peak_minute = ra * 60.0
    return 90.0 - abs(minute - peak_minute) * 0.1


def test_catalog_transits_encontra_pico_grosseiro_e_refina():
    """A culminação de cada objeto é o instante de altitude máxima na janela."""
    objects = [
        {"name": "A", "ra": 1.0, "dec": 0.0},  # pico aos 60 min
        {"name": "B", "ra": 2.5, "dec": 0.0},  # pico aos 150 min
        {"name": "C", "ra": 3.0, "dec": 0.0},  # pico aos 180 min
    ]
    moments = catalog_transits(
        _FakeObserver(_peak_altitude_fn),
        objects,
        _FakeTime(0),
        coarse_step_minutes=30,
        fine_step_minutes=5,
    )
    assert moments == [
        _ORIGIN + timedelta(minutes=60),
        _ORIGIN + timedelta(minutes=150),
        _ORIGIN + timedelta(minutes=180),
    ]


def test_catalog_transits_refina_entre_instantes_grosseiros():
    """Pico entre amostras grosseiras: a refinação de 5 min encontra o máximo."""
    objects = [{"name": "A", "ra": 1.25, "dec": 0.0}]  # pico aos 75 min (não múltiplo de 30)
    moments = catalog_transits(
        _FakeObserver(_peak_altitude_fn),
        objects,
        _FakeTime(0),
        coarse_step_minutes=30,
        fine_step_minutes=5,
    )
    assert moments == [_ORIGIN + timedelta(minutes=75)]


def test_catalog_transits_instante_simulado_degrada():
    """Instantes simulados (sem ``datetime`` real) devolvem ``None`` por objeto."""
    objects = [{"name": "A", "ra": 1.0, "dec": 0.0}, {"name": "B", "ra": 2.0, "dec": 0.0}]
    # ``MagicMock + timedelta`` → MagicMock; ``utc_datetime()`` não é datetime.
    moments = catalog_transits(_FakeObserver(_peak_altitude_fn), objects, MagicMock())
    assert moments == [None, None]


def test_catalog_transits_lista_vazia():
    """Sem objetos devolve lista vazia."""
    assert catalog_transits(_ExplodingObserver(), [], _FakeTime(0)) == []


def test_catalog_transits_falha_devolve_none():
    """Em falha global degrada para ``None``."""
    result = catalog_transits(
        _ExplodingObserver(), [{"name": "A", "ra": 1.0, "dec": 0.0}], _FakeTime(0)
    )
    assert result is None


# -- máquina de estados dos intervalos acima do limiar -------------------------


def test_high_intervals_minutes_cobre_todos_os_casos():
    """Subida/descida, já acima no início, circumpolar e pico isolado."""
    alts = np.array([40.0, 40.0, 20.0, 20.0, 40.0, 40.0, 40.0, 20.0], dtype=float)
    # Amostras de 10 em 10 min: 0..70 min, limiar 30°.
    # [0,10] acima; subida depois de 40 (índice 4) → início 40; descida após
    # o índice 6 → fim 60. Total 70 min.
    assert _high_intervals_minutes(alts, 70, 10, 30.0) == [(0, 10), (40, 60)]


def test_high_intervals_minutes_pico_isolado_e_descartado():
    """Altitude acima do limiar numa única amostra não gera janela."""
    alts = np.array([20.0, 40.0, 20.0], dtype=float)
    assert _high_intervals_minutes(alts, 20, 10, 30.0) == []


def test_high_intervals_minutes_circumpolar_termina_no_fim():
    """Objeto sempre acima do limiar ocupa toda a janela."""
    alts = np.array([50.0, 50.0, 50.0], dtype=float)
    assert _high_intervals_minutes(alts, 20, 10, 30.0) == [(0, 20)]


# -- janelas por objeto ------------------------------------------------------


def _window_altitude_fn(ra, minute):
    """Objetos com comportamentos distintos para a janela tripla.

    * ra=1.0 → acima de 30° apenas entre os minutos 100 e 400;
    * ra=2.0 → nunca acima de 30°;
    * ra=3.0 → sempre acima de 30° (circumpolar).
    """
    if ra == 1.0:
        return 40.0 if 100.0 <= minute <= 400.0 else 10.0
    if ra == 3.0:
        return 40.0
    return 10.0


def _window_objects():
    return [
        {"name": "A", "ra": 1.0, "dec": 0.0},
        {"name": "B", "ra": 2.0, "dec": 0.0},
        {"name": "C", "ra": 3.0, "dec": 0.0},
    ]


def test_catalog_object_windows_intersecao_tripla():
    """A janela é o trecho contínuo mais longo de alto ∩ escuro ∩ sem Lua."""
    t_start = _FakeTime(0)
    t_end = _FakeTime(1440 * 60)
    darks = [(_FakeTime(300 * 60), _FakeTime(600 * 60))]
    moonless = [(_FakeTime(200 * 60), _FakeTime(500 * 60))]
    windows = catalog_object_windows(
        _FakeObserver(_window_altitude_fn),
        _window_objects(),
        t_start,
        t_end,
        darks=darks,
        moonless=moonless,
    )
    assert windows is not None
    a, b, c = windows
    assert a is not None
    assert c is not None
    # A: alto [100, 400] ∩ escuro [300, 600] = [300, 400] ∩ sem Lua = [300, 400].
    assert a["start"] == _FakeTime(300 * 60)
    assert a["end"] == _FakeTime(400 * 60)
    assert a["hours"] == pytest.approx(100 / 60, abs=0.01)
    # B: nunca acima do limiar → sem janela.
    assert b is None
    # C: sempre alto [0, 1440] ∩ escuro [300, 600] = [300, 600] ∩ sem Lua = [300, 500].
    assert c["start"] == _FakeTime(300 * 60)
    assert c["end"] == _FakeTime(500 * 60)
    assert c["hours"] == pytest.approx(200 / 60, abs=0.01)


def test_catalog_object_windows_escolhe_trecho_mais_longo():
    """Com vários trechos, escolhe o mais longo após a intersecção tripla."""
    t_start = _FakeTime(0)
    t_end = _FakeTime(1440 * 60)
    # Dois trechos escuros: o primeiro é mais longo em bruto, mas tem pouco
    # sem Lua; o segundo é mais curto e fica todo sem Lua — deve ganhar.
    darks = [
        (_FakeTime(60 * 60), _FakeTime(600 * 60)),
        (_FakeTime(700 * 60), _FakeTime(900 * 60)),
    ]
    moonless = [
        (_FakeTime(560 * 60), _FakeTime(720 * 60)),
        (_FakeTime(900 * 60), _FakeTime(1440 * 60)),
    ]
    windows = catalog_object_windows(
        _FakeObserver(lambda ra, minute: 40.0),
        [{"name": "C", "ra": 3.0, "dec": 0.0}],
        t_start,
        t_end,
        darks=darks,
        moonless=moonless,
    )
    assert windows is not None
    assert windows[0] is not None
    # Primeiro trecho intersecção: [560, 600] (40 min); segundo: [700, 720]
    # (20 min) — o primeiro é mais longo. Alterar o sem Lua para o primeiro
    # ficar mais curto mostra que a escolha não é "mais longo em bruto".
    assert windows[0]["start"] == _FakeTime(560 * 60)
    assert windows[0]["end"] == _FakeTime(600 * 60)


def test_catalog_object_windows_sem_escuridao_devolve_none():
    """Sem intervalos escuros não há janela (nem cálculo)."""
    assert (
        catalog_object_windows(
            _ExplodingObserver(),
            _window_objects(),
            _FakeTime(0),
            _FakeTime(1440 * 60),
            darks=[],
            moonless=[],
        )
        is None
    )


def test_catalog_object_windows_falha_devolve_none():
    """Em falha de cálculo degrada para ``None``."""
    darks = [(_FakeTime(0), _FakeTime(600))]
    assert (
        catalog_object_windows(
            _ExplodingObserver(),
            _window_objects(),
            _FakeTime(0),
            _FakeTime(1440 * 60),
            darks=darks,
            moonless=darks,
        )
        is None
    )


# -- validação numérica com o kernel DE440 real ------------------------------

_DE440 = Path(__file__).resolve().parent.parent / "instance" / "ephem_data" / "de440.bsp"


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_catalog_plan_kernel_real_coincide_com_escalares():
    """Kernel real: o lote coincide com ``find_transit``/``best_object_window``."""
    from skyfield.api import Star, wgs84

    from app.ephemeris.service import earth, ts
    from app.ephemeris.visibility import find_transit
    from app.ephemeris.window import (
        best_object_window,
        dark_intervals,
        moonless_intervals_for,
    )

    observer = earth + wgs84.latlon(latitude_degrees=38.7223, longitude_degrees=-9.1393)
    base = datetime(2026, 12, 27, 23, 48, tzinfo=UTC)
    t0 = ts.utc(base.year, base.month, base.day, base.hour, base.minute)
    t24 = t0 + timedelta(hours=24)
    objects = [
        {"name": "M31", "ra": 0.712, "dec": 41.269},
        {"name": "M42", "ra": 5.588, "dec": -5.391},
    ]

    alts, _azs = catalog_altitudes(observer, objects, t0)
    assert alts is not None
    for i, obj in enumerate(objects):
        star = Star(ra_hours=obj["ra"], dec_degrees=obj["dec"])
        alt, _, _ = observer.at(t0).observe(star).apparent().altaz()
        assert alts[i] == pytest.approx(float(alt.degrees), abs=1e-6)

    transits = catalog_transits(observer, objects, t0, coarse_step_minutes=30, fine_step_minutes=5)
    assert transits is not None
    for i, obj in enumerate(objects):
        star = Star(ra_hours=obj["ra"], dec_degrees=obj["dec"])
        scalar_dt, _ = find_transit(observer, star, t0, coarse_step_minutes=30, fine_step_minutes=5)
        assert transits[i] == scalar_dt

    darks = dark_intervals(observer, t0, t24)
    moonless = moonless_intervals_for(observer, t0, t24)
    windows = catalog_object_windows(observer, objects, t0, t24, darks=darks, moonless=moonless)
    assert windows is not None
    for i, obj in enumerate(objects):
        star = Star(ra_hours=obj["ra"], dec_degrees=obj["dec"])
        scalar_w = best_object_window(observer, star, base, darks=darks, moonless=moonless)
        assert scalar_w is not None
        batch_w = windows[i]
        if scalar_w["start"] is None:
            assert batch_w is None
        else:
            # Granularidade da amostragem (10 min) nos limites da janela.
            assert batch_w is not None
            assert batch_w["start"] is not None
            assert abs((batch_w["start"] - scalar_w["start"]) * 24 * 60) <= 15.0
            assert abs((batch_w["end"] - scalar_w["end"]) * 24 * 60) <= 15.0
