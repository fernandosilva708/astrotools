# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos planetas no planeador de sessão (cartões e gráfico).

Os cálculos de planetas são simulados para isolar a rota e garantir a
degradação graciosa quando as efemérides falham; a validação numérica com o
kernel DE440 real vive em ``tests/test_planet_plan.py``.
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
        user = User(username="planplanetas", email="planplanetas@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
    client.post("/auth/login", data={"username": "planplanetas", "password": "password123"})
    return client


def _mock_location():
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    return mock_loc


def _mock_observer(mock_earth, alt_degrees=45.0):
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = alt_degrees
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)
    return mock_observer


@patch("app.planner.routes.planet_object_windows")
@patch("app.planner.routes.planet_transits")
@patch("app.planner.routes.planet_positions")
@patch("app.planner.routes.moonless_intervals_for", return_value=[MagicMock()])
@patch("app.planner.routes.dark_intervals", return_value=[MagicMock()])
@patch("app.planner.routes.best_moonless_window", return_value=None)
@patch("app.planner.routes.moon_rise_set", return_value=(None, None))
@patch("app.planner.routes.moon_altaz", return_value=(30.0, 180.0))
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_mostra_planetas_com_transito_e_janela(
    mock_location,
    mock_earth,
    mock_ts,
    mock_planets,
    mock_moon_altaz,
    mock_moon_rise_set,
    mock_best_moonless,
    mock_darks,
    mock_moonless,
    mock_positions,
    mock_transits,
    mock_windows,
    auth_client,
):
    """Os planetas entram nos cartões com culminação e melhor janela."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_planets.__getitem__.return_value = MagicMock(name="lua")
    mock_positions.return_value = [
        {"name": "Marte", "alt_deg": 45.0, "az_deg": 120.0, "ra_deg": 100.0, "dec": 10.0},
        {"name": "Vénus", "alt_deg": 5.0, "az_deg": 270.0, "ra_deg": 50.0, "dec": -5.0},
    ]
    mock_transits.return_value = {
        "Marte": datetime(2026, 12, 27, 23, 30, tzinfo=UTC),
        "Vénus": datetime(2026, 12, 28, 9, 0, tzinfo=UTC),
    }
    mock_windows.return_value = {
        "Marte": {
            "start": datetime(2026, 12, 27, 23, 0, tzinfo=UTC),
            "end": datetime(2026, 12, 28, 1, 0, tzinfo=UTC),
            "hours": 2.0,
        },
        "Vénus": None,
    }

    response = auth_client.get("/planner/")
    assert response.status_code == 200
    body = response.data.decode()
    assert "Marte" in body
    assert "Vénus" in body
    assert "23:30" in body
    assert "23:00 – 01:00" in body
    # A janela/culminação só é pedida para os planetas visíveis (Marte).
    assert mock_windows.call_args.kwargs["darks"] is not None


@patch("app.planner.routes.planet_positions", return_value=None)
@patch("app.planner.routes.best_moonless_window", return_value=None)
@patch("app.planner.routes.moonless_intervals_for", return_value=[])
@patch("app.planner.routes.dark_intervals", return_value=[])
@patch("app.planner.routes.moon_rise_set", return_value=(None, None))
@patch("app.planner.routes.moon_altaz", return_value=(30.0, 180.0))
@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_sem_planetas_nao_rebenta(
    mock_location,
    mock_earth,
    mock_ts,
    mock_planets,
    mock_moon_altaz,
    mock_moon_rise_set,
    mock_darks,
    mock_moonless,
    mock_best_moonless,
    mock_positions,
    auth_client,
):
    """Falha no cálculo dos planetas degrada graciosamente (sem cartões)."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_planets.__getitem__.return_value = MagicMock(name="lua")

    response = auth_client.get("/planner/")
    assert response.status_code == 200
    assert "Marte" not in response.data.decode()


@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_chart_planeta_marte(mock_location, mock_earth, mock_ts, mock_planets, auth_client):
    """O gráfico de um planeta resolve pelo nome PT sem catálogo MPC."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth, alt_degrees=30.0)
    mock_planets.__getitem__.return_value = MagicMock(name="marte")

    response = auth_client.get("/planner/chart/Marte")
    assert response.status_code == 200
    data = response.get_json()
    assert data["object"] == "Marte"
    assert len(data["labels"]) == 13
    assert len(data["altitudes"]) == 13
    assert data["altitudes"][0] == 30.0
    mock_planets.__getitem__.assert_any_call("mars barycenter")


@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_chart_planeta_venus_com_acento(
    mock_location, mock_earth, mock_ts, mock_planets, auth_client
):
    """Vénus (com acento, como no datalist) resolve para o planeta Vénus."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth, alt_degrees=20.0)
    mock_planets.__getitem__.return_value = MagicMock(name="venus")

    response = auth_client.get("/planner/chart/Vénus")
    assert response.status_code == 200
    data = response.get_json()
    assert data["object"] == "Vénus"
    assert len(data["altitudes"]) == 13
    mock_planets.__getitem__.assert_any_call("venus barycenter")


@patch("app.planner.routes.planets")
@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_chart_planeta_sem_kernel_devolve_503(
    mock_location, mock_earth, mock_ts, mock_planets, auth_client
):
    """Sem kernel DE440 o gráfico de um planeta responde 503 controlado."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel DE440 indisponível")

    response = auth_client.get("/planner/chart/Marte")
    assert response.status_code == 503


@patch("app.planner.routes.ts")
@patch("app.planner.routes.earth")
@patch("app.utils.LocationService.get_current_location")
def test_planner_chart_objeto_desconhecido_404(mock_location, mock_earth, mock_ts, auth_client):
    """Objeto fora do catálogo e dos planetas continua a dar 404 controlado."""
    mock_location.return_value = _mock_location()
    _mock_observer(mock_earth)

    response = auth_client.get("/planner/chart/Plutão")
    assert response.status_code == 404
    data = response.get_json()
    assert data["error_key"] == "planner_object_not_found"
