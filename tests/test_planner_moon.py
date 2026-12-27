# SPDX-License-Identifier: GPL-2.0-only
"""Testes do cartão "Condições da Lua" no planeador de sessão.

O cartão só depende de efemérides (kernel DE440) e do ciclo lunar partilhado
(``app.ephemeris.moon``); aqui os cálculos são simulados para isolar a rota e
garantir a degradação graciosa quando as efemérides não estão disponíveis.
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.ephemeris.service import EphemerisDataUnavailable
from app.models import User

_PHASE_FULL = {
    "phase_name": "Lua Cheia",
    "phase_key": "moon_phase_full",
    "illumination": 100,
    "age_days": 14.8,
}


@pytest.fixture
def auth_client(client, app):
    with app.app_context():
        user = User(username="planmoonus", email="planmoon@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
    client.post("/auth/login", data={"username": "planmoonus", "password": "password123"})
    return client


def _mock_location():
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    return mock_loc


def _mock_observer(mock_earth):
    """Configura o observador simulado para a lista de objetos do planeador."""
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 45.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)
    return mock_observer


@patch("app.planner.routes.moon_rise_set")
@patch("app.planner.routes.moon_altaz")
@patch("app.planner.routes.moon_phase_at")
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_mostra_cartao_da_lua(
    mock_location,
    mock_earth,
    mock_ts,
    mock_planets,
    mock_phase,
    mock_altaz,
    mock_rise_set,
    auth_client,
):
    """Com efemérides, o cartão mostra fase, iluminação, posição e nascer/pôr."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_planets.__getitem__.return_value = MagicMock(name="lua")
    mock_phase.return_value = _PHASE_FULL
    mock_altaz.return_value = (35.2, 179.8)
    # Nascer fora da janela (—) e pôr a uma hora concreta (formatada no fuso local).
    mock_rise_set.return_value = (None, datetime(2026, 12, 27, 23, 30, tzinfo=UTC))

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")
    assert 'data-i18n="planner_moon_title"' in html
    assert "Condições da Lua" in html
    # Nome traduzível no cliente com fallback PT visível (mesmo padrão do painel).
    assert 'data-i18n="moon_phase_full"' in html
    assert "Lua Cheia" in html
    assert "100%" in html
    assert "35.2°" in html
    assert "179.8°" in html
    assert "Visível" in html


@patch("app.planner.routes.moon_altaz")
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_cartao_da_lua_abaixo_do_horizonte(
    mock_location, mock_earth, mock_ts, mock_planets, mock_altaz, auth_client
):
    """Lua com altitude negativa assinala "Abaixo do Horizonte"."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_planets.__getitem__.return_value = MagicMock(name="lua")
    mock_altaz.return_value = (-15.0, 90.0)

    with patch("app.planner.routes.moon_rise_set", return_value=(None, None)):
        resp = auth_client.get("/planner/")
    html = resp.data.decode("utf-8")
    assert "Abaixo do Horizonte" in html
    assert "-15.0°" in html


@patch("app.planner.routes.moon_altaz", side_effect=RuntimeError("falha simulada"))
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_cartao_da_lua_omitido_em_falha(
    mock_location, mock_earth, mock_ts, mock_planets, mock_altaz, auth_client
):
    """Falha no cálculo lunar não rebenta a página: o cartão fica omitido."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_planets.__getitem__.return_value = MagicMock(name="lua")

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    # O comentário explicativo no template menciona a Lua; a asserção usa a
    # chave i18n do título do cartão, que só existe quando o cartão é renderizado.
    assert 'data-i18n="planner_moon_title"' not in resp.data.decode("utf-8")


@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_cartao_da_lua_omitido_sem_efemerides(
    mock_location, mock_earth, mock_ts, mock_planets, auth_client
):
    """Sem kernel DE440 (``planets`` lança), o cartão é omitido graciosamente."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)

    def _raise(_key):
        raise EphemerisDataUnavailable("kernel indisponível")

    mock_planets.__getitem__.side_effect = _raise
    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    assert 'data-i18n="planner_moon_title"' not in resp.data.decode("utf-8")


# -- calendário lunar no planeador -----------------------------------------------


@patch("app.planner.routes.next_moon_phases")
@patch("app.planner.routes.moon_rise_set")
@patch("app.planner.routes.moon_altaz")
@patch("app.planner.routes.moon_phase_at")
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_mostra_calendario_lunar(
    mock_location,
    mock_earth,
    mock_ts,
    mock_planets,
    mock_phase,
    mock_altaz,
    mock_rise,
    mock_next,
    auth_client,
):
    """O planeador lista as próximas fases principais com data/hora local."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_phase.return_value = dict(_PHASE_FULL)
    ma = MagicMock()
    ma.degrees = 30.0
    mock_altaz.return_value = (30.0, 180.0)
    mock_rise.return_value = (None, None)
    mock_next.return_value = [
        {
            "phase_name": "Lua Cheia",
            "phase_key": "moon_phase_full",
            "moment": datetime(2027, 1, 3, 23, 38),
            "days_ahead": 1.6,
        },
        {
            "phase_name": "Quarto Minguante",
            "phase_key": "moon_phase_last_quarter",
            "moment": datetime(2027, 1, 10, 11, 26),
            "days_ahead": 8.6,
        },
    ]

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'data-i18n="dash_moon_calendar"' in html
    assert 'data-i18n="moon_phase_full"' in html
    assert "Lua Cheia" in html
    # Instantes formatados no fuso local; o ano é incluído por ser diferente
    # do corrente (2027 vs 2026 no momento de execução dos testes).
    assert "03/01/2027 23:38" in html
    assert "10/01/2027 11:26" in html


@patch("app.planner.routes.next_moon_phases")
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_calendario_lunar_sem_kernel(
    mock_location, mock_earth, mock_ts, mock_planets, mock_next, auth_client
):
    """Sem kernel DE440 o calendário continua visível (não depende dele)."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_earth.__add__.side_effect = EphemerisDataUnavailable("sem kernel")
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("sem kernel")
    mock_next.return_value = [
        {
            "phase_name": "Lua Nova",
            "phase_key": "moon_phase_new",
            "moment": datetime(2027, 1, 9, 4, 2),
            "days_ahead": 0.1,
        }
    ]

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'data-i18n="dash_moon_calendar"' in html
    assert "Lua Nova" in html


@patch("app.planner.routes.next_moon_phases", side_effect=RuntimeError("falha simulada"))
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_calendario_lunar_omitido_em_falha(
    mock_location, mock_earth, mock_ts, mock_planets, mock_next, auth_client
):
    """Falha no calendário lunar não rebenta a página: bloco omitido."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    ma = MagicMock()
    ma.degrees = -20.0
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("sem kernel")

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    assert 'data-i18n="dash_moon_calendar"' not in resp.get_data(as_text=True)
