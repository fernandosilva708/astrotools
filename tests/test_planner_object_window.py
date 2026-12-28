# SPDX-License-Identifier: GPL-2.0-only
"""Testes da linha "Melhor Janela" por objeto no planeador de sessão.

A janela tripla (objeto acima de 30° + céu escuro + sem Lua) é calculada em
lote pela função ``app.ephemeris.catalog_plan.catalog_object_windows``
(contrato de ``best_object_window``, vectorizado para o catálogo); aqui é
simulada para isolar a rota e garantir a degradação graciosa quando o
cálculo falha ou não há janela válida.
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.models import User


@pytest.fixture
def auth_client(client, app):
    with app.app_context():
        user = User(username="planobjus", email="planobjus@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
    client.post("/auth/login", data={"username": "planobjus", "password": "password123"})
    return client


def _mock_location():
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    return mock_loc


def _mock_observer(mock_earth, alt_degrees=45.0):
    """Configura o observador simulado com a altitude dada."""
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = alt_degrees
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)
    return mock_observer


def _mock_time(hour, minute):
    """``Time`` simulado com ``utc_datetime`` fixo (Lisboa em Dezembro = UTC)."""
    return MagicMock(utc_datetime=lambda: datetime(2026, 12, 27, hour, minute, tzinfo=UTC))


@patch("app.planner.routes.catalog_object_windows")
@patch("app.planner.routes.best_moonless_window", return_value=None)
@patch("app.planner.routes.moonless_intervals_for", return_value=[MagicMock()])
@patch("app.planner.routes.dark_intervals", return_value=[MagicMock()])
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_objeto_visivel_mostra_melhor_janela(
    mock_location,
    mock_earth,
    mock_ts,
    mock_planets,
    mock_darks,
    mock_moonless_ivs,
    mock_moonless,
    mock_batch_windows,
    auth_client,
):
    """Objeto visível com janela válida ganha a linha "Melhor Janela"."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_batch_windows.return_value = [
        {
            "start": _mock_time(21, 30),
            "end": _mock_time(2, 15),
            "hours": 4.75,
        }
    ]

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'data-i18n="planner_object_window"' in body
    assert "21:30" in body
    assert "02:15" in body
    assert "4.75" in body
    assert 'data-i18n="dash_dark_hours"' in body
    # Intervalos partilhados calculados uma única vez (não por objeto).
    assert mock_darks.call_count == 1
    assert mock_moonless_ivs.call_count == 1


@patch("app.planner.routes.catalog_object_windows")
@patch("app.planner.routes.best_moonless_window", return_value=None)
@patch("app.planner.routes.moonless_intervals_for", return_value=[MagicMock()])
@patch("app.planner.routes.dark_intervals", return_value=[MagicMock()])
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_objeto_sem_janela_omite_linha(
    mock_location,
    mock_earth,
    mock_ts,
    mock_planets,
    mock_darks,
    mock_moonless_ivs,
    mock_moonless,
    mock_batch_windows,
    auth_client,
):
    """Sem janela válida (zeros), a linha é omitida no cartão."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_batch_windows.return_value = [{"start": None, "end": None, "hours": 0.0}]

    resp = auth_client.get("/planner/")
    body = resp.data.decode("utf-8")
    assert 'data-i18n="planner_object_window"' not in body


@patch("app.planner.routes.catalog_object_windows")
@patch("app.planner.routes.best_moonless_window", return_value=None)
@patch("app.planner.routes.moonless_intervals_for", return_value=[MagicMock()])
@patch("app.planner.routes.dark_intervals", return_value=[MagicMock()])
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_janela_objeto_omitida_em_falha(
    mock_location,
    mock_earth,
    mock_ts,
    mock_planets,
    mock_darks,
    mock_moonless_ivs,
    mock_moonless,
    mock_batch_windows,
    auth_client,
):
    """Falha no cálculo (``None``) não rebenta a página: linha omitida."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_batch_windows.return_value = None

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    assert 'data-i18n="planner_object_window"' not in resp.data.decode("utf-8")


@patch("app.planner.routes.catalog_object_windows")
@patch("app.planner.routes.best_moonless_window", return_value=None)
@patch("app.planner.routes.moonless_intervals_for", return_value=[MagicMock()])
@patch("app.planner.routes.dark_intervals", return_value=[MagicMock()])
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_objeto_invisivel_nao_calcula_janela(
    mock_location,
    mock_earth,
    mock_ts,
    mock_planets,
    mock_darks,
    mock_moonless_ivs,
    mock_moonless,
    mock_batch_windows,
    auth_client,
):
    """Objetos abaixo do horizonte não gastam cálculo de janela."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth, alt_degrees=-5.0)

    resp = auth_client.get("/planner/")
    assert resp.status_code == 200
    mock_batch_windows.assert_not_called()
