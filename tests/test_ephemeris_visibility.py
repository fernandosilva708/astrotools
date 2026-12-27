# SPDX-License-Identifier: GPL-2.0-only
"""Testes do módulo partilhado de visibilidade ``app/ephemeris/visibility.py``.

Cobre a culminação e o nascer/pôr por amostragem (curvas simuladas), a
refinação de 1 minuto (pico e cruzamentos do horizonte), a degradação
graciosa em falha e com instantes simulados, e a validação numérica contra o
kernel DE440 real quando está disponível.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.ephemeris.visibility import find_rise_set, find_transit


class _FakeAngle:
    """Mimeta o objecto de ângulo do Skyfield (atributo ``degrees``)."""

    def __init__(self, degrees: float):
        self.degrees = degrees


class _FakeObserver:
    """Curva de altitude triangular: pico às ``peak_minute`` minutos de ``t0``.

    Suporta a interface Skyfield usada por ``find_transit``
    (``at().observe().apparent().altaz()`` — que devolve tuplo com o ângulo
    de altitude em primeiro lugar); ``t0`` é um datetime UTC.
    """

    def __init__(self, t0: datetime, peak_minute: float = 300.0, peak_alt: float = 70.0):
        self._t0 = t0
        self._peak_minute = peak_minute
        self._peak_alt = peak_alt
        self._t = t0

    def at(self, t):
        self._t = t
        return self

    def observe(self, body):
        return self

    def apparent(self):
        return self

    def altaz(self):
        minutes = (self._t - self._t0).total_seconds() / 60.0
        alt = self._peak_alt - abs(minutes - self._peak_minute) * 0.5
        return (_FakeAngle(alt),)


class _FailingObserver:
    """Observador que rebenta sempre (falha de cálculo → degradação graciosa)."""

    def at(self, t):
        raise RuntimeError("kernel em falha")


def test_find_transit_pico_no_instante_esperado():
    """O pico da curva triangular é encontrado no minuto esperado."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    observer = _FakeObserver(t0, peak_minute=300.0, peak_alt=70.0)
    transit_time, max_alt = find_transit(observer, object(), t0)
    assert transit_time == t0 + timedelta(minutes=300)
    assert max_alt == pytest.approx(70.0)


def test_find_transit_refinacao_fina_encontra_pico_entre_amostras():
    """A refinação de 1 minuto encontra um pico que cai entre amostras de 10."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    # Pico no minuto 305: as amostras grossas (300 e 310) ficam ambas a 67,5°;
    # sem refinação fina o pico seria reportado com até 5 minutos de erro.
    observer = _FakeObserver(t0, peak_minute=305.0, peak_alt=70.0)
    transit_time, max_alt = find_transit(observer, object(), t0)
    assert transit_time == t0 + timedelta(minutes=305)
    assert max_alt == pytest.approx(70.0)


def test_find_transit_falha_devolve_nones():
    """Se o observador rebenta, devolve ``(None, None)`` para degradar."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    transit_time, max_alt = find_transit(_FailingObserver(), object(), t0)
    assert transit_time is None
    assert max_alt is None


def test_find_transit_instante_simulado_devolve_nones():
    """Com instante de partida simulado (MagicMock) o guard de datetime actua."""
    observer = _FakeObserver(datetime(2026, 6, 28, 0, 0), peak_minute=0.0)
    # t_start MagicMock: `+ timedelta` e `.utc_datetime()` produzem um objecto
    # que não é datetime — o guard devolve (None, None) em vez de publicar
    # um instantâneo sem sentido (cenário dos testes mockados da rota).
    transit_time, max_alt = find_transit(observer, object(), MagicMock())
    assert transit_time is None
    assert max_alt is None


def test_find_transit_passos_parametrizaveis_planeador():
    """Passos 30/5 min (orçamento do planeador) encontram pico entre amostras.

    Curva triangular com pico no minuto 315: a varredura grosseira de 30
    minutos amostra 300 e 330 (ambas a 62,5° — empate e fica 300); a
    refinação de 5 minutos na janela [270, 330] encontra o pico exacto.
    """
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    observer = _FakeObserver(t0, peak_minute=315.0, peak_alt=70.0)
    transit_time, max_alt = find_transit(
        observer, object(), t0, coarse_step_minutes=30, fine_step_minutes=5
    )
    assert transit_time == t0 + timedelta(minutes=315)
    assert max_alt == pytest.approx(70.0)


class _FlatObserver:
    """Altitude constante (corpo circumpolar sempre acima do horizonte)."""

    def __init__(self, altitude: float = 30.0):
        self._altitude = altitude

    def at(self, t):
        return self

    def observe(self, body):
        return self

    def apparent(self):
        return self

    def altaz(self):
        return (_FakeAngle(self._altitude),)


# -- find_rise_set ----------------------------------------------------------------


def test_find_rise_set_cruzamentos_com_refinacao():
    """Nascer/pôr detectados na curva triangular e refinados ao minuto.

    Curva ``70 − |m − 300|·0,5``: cruza o horizonte nos minutos 160 (a subir)
    e 440 (a descer). Com amostras de 10 minutos o cruzamento de subida é
    detectado entre 160 e 170 (a amostra de 160 está exactamente a 0°, que
    não é > 0°); a busca binária devolve o primeiro minuto acima (161) e,
    para o pôr, o último minuto acima do horizonte (439).
    """
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    observer = _FakeObserver(t0, peak_minute=300.0, peak_alt=70.0)
    rise, set_time = find_rise_set(observer, object(), t0)
    assert rise == t0 + timedelta(minutes=161)
    assert set_time == t0 + timedelta(minutes=439)


def test_find_rise_set_corpo_ja_acima_do_horizonte_somente_por():
    """Se o alvo já está acima do horizonte, só o pôr seguinte é reportado."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    # Pico no minuto 100: em t0 a altitude é 20° (> 0); o único cruzamento
    # da janela é o pôr (minuto 240 na curva, refinado para 239).
    observer = _FakeObserver(t0, peak_minute=100.0, peak_alt=70.0)
    rise, set_time = find_rise_set(observer, object(), t0)
    assert rise is None
    assert set_time == t0 + timedelta(minutes=239)


def test_find_rise_set_corpo_circumpolar_devolve_nones():
    """Corpo sempre acima do horizonte: sem cruzamentos, ``(None, None)``."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    rise, set_time = find_rise_set(_FlatObserver(30.0), object(), t0)
    assert rise is None
    assert set_time is None


def test_find_rise_set_falha_devolve_nones():
    """Se o observador rebenta, devolve ``(None, None)`` para degradar."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    rise, set_time = find_rise_set(_FailingObserver(), object(), t0)
    assert rise is None
    assert set_time is None


def test_find_rise_set_instante_simulado_devolve_nones():
    """Com instante de partida simulado (MagicMock) degrada graciosamente."""
    observer = _FakeObserver(datetime(2026, 6, 28, 0, 0), peak_minute=300.0)
    rise, set_time = find_rise_set(observer, object(), MagicMock())
    assert rise is None
    assert set_time is None


# -- validação numérica com o kernel DE440 real ----------------------------------

_DE440 = Path(__file__).resolve().parent.parent / "instance" / "ephem_data" / "de440.bsp"


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_find_transit_kernel_real_e_maximo_local():
    """Kernel real: a culminação de uma estrela é um máximo local na janela."""
    from skyfield.api import Star, wgs84

    from app.ephemeris.service import earth, ts

    observer = earth + wgs84.latlon(latitude_degrees=38.7, longitude_degrees=-9.1)
    t0 = ts.utc(2026, 12, 27, 12, 0)
    star = Star(ra_hours=5.0, dec_degrees=20.0)

    transit_time, max_alt = find_transit(observer, star, t0)
    assert transit_time is not None
    assert max_alt is not None
    t0_utc = t0.utc_datetime()
    assert t0_utc <= transit_time <= t0_utc + timedelta(hours=24)
    # Altitude meridiana de dec +20° desde Lisboa: ~71,3° (com refacção).
    assert 65.0 < max_alt < 75.0
    # O instantâneo devolvido é máximo local: ±1 minuto não sobe mais.
    for delta in (timedelta(minutes=-1), timedelta(minutes=1)):
        neighbour = transit_time + delta
        neighbour_time = ts.utc(
            neighbour.year,
            neighbour.month,
            neighbour.day,
            neighbour.hour,
            neighbour.minute,
            neighbour.second,
        )
        alt_neighbour = float(
            observer.at(neighbour_time).observe(star).apparent().altaz()[0].degrees
        )
        assert alt_neighbour <= max_alt + 0.01


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_find_rise_set_kernel_real_m42():
    """Kernel real: M42 nasce e põe desde Lisboa, por altura da culminação."""
    from skyfield.api import Star, wgs84

    from app.ephemeris.service import earth, ts

    observer = earth + wgs84.latlon(latitude_degrees=38.7, longitude_degrees=-9.1)
    t0 = ts.utc(2026, 12, 27, 12, 0)
    # M42: RA 5h35m, Dec −5°23' (coordenadas do catálogo estático de reserva).
    star = Star(ra_hours=5.583, dec_degrees=-5.391)

    rise, set_time = find_rise_set(observer, star, t0)
    assert rise is not None
    assert set_time is not None
    t0_utc = t0.utc_datetime()
    assert t0_utc <= rise <= t0_utc + timedelta(hours=24)
    assert t0_utc <= set_time <= t0_utc + timedelta(hours=24)
    # Nascer antes de pôr e a culminação cai entre os dois.
    assert rise < set_time
    transit_time, _ = find_transit(observer, star, t0)
    assert transit_time is not None
    assert rise < transit_time < set_time
