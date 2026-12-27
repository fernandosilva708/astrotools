# SPDX-License-Identifier: GPL-2.0-only
"""Testes do cartão "Melhor Janela Sem Lua" no planeador de sessão.

A intersecção da janela escura com os instantes sem Lua é calculada pela
função partilhada ``app.ephemeris.window.best_moonless_window``; aqui é
simulada para isolar a rota e garantir a degradação graciosa quando o
cálculo falha ou não há janela válida.
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.ephemeris.service import EphemerisDataUnavailable
from app.models import User


@pytest.fixture
def auth_client(client, app):
    with app.app_context():
        user = User(username="planmoonle", email="planmoonle@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
    client.post("/auth/login", data={"username": "planmoonle", "password": "password123"})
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


@patch("app.planner.routes.best_moonless_window")
@patch("app.planner.routes.solar_dark_window")
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_mostra_melhor_janela_sem_lua(
    mock_location, mock_earth, mock_ts, mock_planets, mock_dark, mock_moonless, auth_client
):
    """Com janela válida, o cartão mostra o intervalo e a duração."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    # Cartão da Lua omitido (planets lança) para isolar o cartão sem Lua.
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("sem kernel")
    mock_dark.return_value = {"start": None, "end": None, "hours": 0.0}
    mock_moonless.return_value = {
        "start": MagicMock(utc_datetime=lambda: datetime(2026, 12, 27, 23, 10, tzinfo=UTC)),
        "end": MagicMock(utc_datetime=lambda: datetime(2026, 12, 28, 5, 30, tzinfo=UTC)),
        "hours": 6.33,
    }

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")
    assert 'data-i18n="planner_moonless_title"' in html
    assert "6.33" in html
    assert 'data-i18n="dash_dark_hours"' in html
    # Instantes formatados no fuso local (Lisboa em Dezembro é UTC+0).
    assert "23:10" in html
    assert "05:30" in html
    # Sem a mensagem de "sem janela" quando há janela válida.
    assert 'data-i18n="planner_moonless_none"' not in html


@patch("app.planner.routes.best_moonless_window")
@patch("app.planner.routes.solar_dark_window")
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_sem_janela_sem_lua_mostra_aviso(
    mock_location, mock_earth, mock_ts, mock_planets, mock_dark, mock_moonless, auth_client
):
    """Sem janela válida (Lua domina a escuridão), o cartão explica a ausência."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("sem kernel")
    mock_dark.return_value = {"start": None, "end": None, "hours": 0.0}
    mock_moonless.return_value = {"start": None, "end": None, "hours": 0.0}

    resp = auth_client.get("/planner/")
    html = resp.data.decode("utf-8")
    assert 'data-i18n="planner_moonless_title"' in html
    assert 'data-i18n="planner_moonless_none"' in html


@patch("app.planner.routes.best_moonless_window")
@patch("app.planner.routes.solar_dark_window")
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_janela_sem_lua_omitida_em_falha(
    mock_location, mock_earth, mock_ts, mock_planets, mock_dark, mock_moonless, auth_client
):
    """Falha no cálculo (``None``) não rebenta a página: cartão omitido."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("sem kernel")
    mock_dark.return_value = {"start": None, "end": None, "hours": 0.0}
    mock_moonless.return_value = None

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    assert 'data-i18n="planner_moonless_title"' not in resp.data.decode("utf-8")


@patch("app.planner.routes.best_moonless_window")
@patch("app.planner.routes.solar_dark_window")
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_janela_sem_lua_omitida_sem_efemerides(
    mock_location, mock_earth, mock_ts, mock_planets, mock_dark, mock_moonless, auth_client
):
    """Sem kernel DE440 (``earth`` lança), o cartão sem Lua é omitido."""
    mock_location.return_value = _mock_location()
    mock_earth.__add__.side_effect = EphemerisDataUnavailable("sem kernel")

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    mock_moonless.assert_not_called()
    assert 'data-i18n="planner_moonless_title"' not in resp.data.decode("utf-8")
