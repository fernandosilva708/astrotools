# SPDX-License-Identifier: GPL-2.0-only
"""Testes da janela escura astronómica partilhada (``app.ephemeris.sun``).

Migrados de ``tests/test_tonight_service.py`` quando a lógica passou a módulo
partilhado (usada pelo painel "Esta Noite" e pelo planeador de sessão).
"""

from datetime import UTC, datetime
from unittest.mock import patch

import pytest

import app.ephemeris.sun as sun_mod
from app.ephemeris.service import ts

_MIDNOON = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


def test_solar_dark_window_sem_cruzamentos_devolve_zeros(app):
    """Sol sempre acima do limiar: sem janela escura."""
    with patch.object(sun_mod, "planets", {"sun": object()}):
        with patch.object(sun_mod, "altitude_of", return_value=10.0):
            with app.app_context():
                dark = sun_mod.solar_dark_window(object(), _MIDNOON)
    assert dark == {"start": None, "end": None, "hours": 0.0}


def test_solar_dark_window_falha_altitude_nao_fatal(app):
    """Se a altitude falhar no instante inicial, assume 'não escuro'."""
    calls = {"n": 0}

    def flaky_alt(t):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("falha de efemérides")
        return -30.0

    with patch.object(sun_mod, "planets", {"sun": object()}):
        with patch.object(sun_mod, "altitude_of", side_effect=flaky_alt):
            with app.app_context():
                dark = sun_mod.solar_dark_window(object(), _MIDNOON)
    assert dark["start"] is None or dark["hours"] >= 0.0  # não rebentou


def test_solar_dark_window_ja_escuro_com_cruzamento_ascending(app):
    """Já está escuro e o sol nasce dentro das 24 h: janela até esse nascer."""
    with patch.object(sun_mod, "planets", {"sun": object()}):
        with patch.object(sun_mod, "altitude_of", return_value=-25.0):
            # find_discrete devolve um único cruzamento ascendente (o Sol nasce).
            with patch.object(sun_mod, "find_discrete") as fd:
                with app.app_context():
                    fake_t = ts.utc(2026, 12, 26, 7, 0)
                    fd.return_value = ([fake_t], [True])
                    dark = sun_mod.solar_dark_window(object(), _MIDNOON)
    assert dark["hours"] > 0.0
    assert dark["end"] is not None


def test_solar_dark_window_sem_cruzamento_descendente_devolve_zeros(app):
    """Não escuro e sem descida abaixo de −18° no período."""
    with patch.object(sun_mod, "planets", {"sun": object()}):
        with patch.object(sun_mod, "altitude_of", return_value=5.0):
            with patch.object(sun_mod, "find_discrete", return_value=([], [])):
                with app.app_context():
                    dark = sun_mod.solar_dark_window(object(), _MIDNOON)
    assert dark == {"start": None, "end": None, "hours": 0.0}


def test_solar_dark_window_datetime_naive_assumido_utc(app):
    """Datetime naive é tratado como UTC sem rebentar."""
    naive = datetime(2026, 12, 25, 12, 0)  # sem tzinfo
    with patch.object(sun_mod, "planets", {"sun": object()}):
        with patch.object(sun_mod, "altitude_of", return_value=5.0):
            with patch.object(sun_mod, "find_discrete", return_value=([], [])):
                with app.app_context():
                    dark = sun_mod.solar_dark_window(object(), naive)
    assert dark == {"start": None, "end": None, "hours": 0.0}


def test_solar_dark_window_descida_e_nascer_posteriores(app):
    """Não escuro no início, desce aos −18° e volta a nascer: janela completa."""
    with patch.object(sun_mod, "planets", {"sun": object()}):
        with patch.object(sun_mod, "altitude_of", return_value=5.0):
            with patch.object(sun_mod, "find_discrete") as fd:
                with app.app_context():
                    t_down = ts.utc(2026, 12, 25, 20, 0)
                    t_up = ts.utc(2026, 12, 26, 7, 30)
                    fd.return_value = ([t_down, t_up], [False, True])
                    dark = sun_mod.solar_dark_window(object(), _MIDNOON)
    assert dark["start"] is not None and dark["end"] is not None
    assert dark["hours"] > 0.0


def test_solar_dark_window_janela_personalizada(app):
    """``window_hours`` encurta o período de procura."""
    with patch.object(sun_mod, "planets", {"sun": object()}):
        with patch.object(sun_mod, "altitude_of", return_value=5.0):
            with patch.object(sun_mod, "find_discrete", return_value=([], [])) as fd:
                with app.app_context():
                    sun_mod.solar_dark_window(object(), _MIDNOON, window_hours=6.0)
                    t_start_arg, t_end_arg, _indicator = fd.call_args[0]
    # A janela pedida é de 6 horas (não as 24 predefinidas).
    assert abs(float(t_end_arg - t_start_arg) * 24.0 - 6.0) < 1e-6


# -- estado do céu (twilight_state) ----------------------------------------------


@pytest.mark.parametrize(
    ("altitude", "expected_key"),
    [
        (10.0, "eph_sky_day"),  # Sol acima do horizonte
        (-0.833, "eph_sky_civil"),  # exactamente no limiar: banda mais clara
        (-3.0, "eph_sky_civil"),  # crepúsculo civil
        (-6.0, "eph_sky_civil"),  # limiar civil/náutico: banda mais clara
        (-9.0, "eph_sky_nautical"),  # crepúsculo náutico
        (-12.0, "eph_sky_nautical"),  # limiar náutico/astronómico: banda mais clara
        (-15.0, "eph_sky_astronomical"),  # crepúsculo astronómico
        (-18.0, "eph_sky_astronomical"),  # limiar: ainda crepúsculo (escuridão é < −18°)
        (-18.1, "eph_sky_night"),  # logo abaixo: noite astronómica
        (-40.0, "eph_sky_night"),  # noite profunda
    ],
)
def test_twilight_state_bands(altitude, expected_key):
    """Cada banda de altitude do Sol devolve a chave i18n correcta."""
    _label, key = sun_mod.twilight_state(altitude)
    assert key == expected_key


def test_twilight_state_rotulos_pt_nao_vazios():
    """Cada estado tem rótulo PT (fallback visível) e chave i18n própria."""
    for state, (label, key) in sun_mod.SKY_STATE_KEYS.items():
        assert label, f"estado {state} sem rótulo PT"
        assert key.startswith("eph_sky_"), f"estado {state} com chave inesperada: {key}"
