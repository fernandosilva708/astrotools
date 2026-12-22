# SPDX-License-Identifier: GPL-2.0-only
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.models import User


@pytest.fixture
def auth_client(client, app):
    with app.app_context():
        user = User(username="planneruser", email="planner@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()

    client.post("/auth/login", data={"username": "planneruser", "password": "password123"})
    return client


@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_index(mock_ts, mock_earth, mock_location, auth_client):
    # Mock location
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc

    # Mock observer and altaz
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer

    mock_altaz = MagicMock()
    mock_altaz.degrees = 45.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/")
    assert response.status_code == 200
    assert b"45.0" in response.data  # Verifica se a altitude renderizou


@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_search_by_date_and_time(mock_ts, mock_earth, mock_location, auth_client):
    """A pesquisa por data/hora mostra os objetos visíveis nesse instante."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 45.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/?data=2026-12-24&hora=23:00")
    assert response.status_code == 200
    body = response.data.decode()
    assert "A mostrar objetos visíveis em" in body
    assert "2026-12-24 23:00" in body
    # O instante pedido é interpretado no fuso local e convertido para UTC.
    called_with = mock_ts.utc.call_args[0]
    assert called_with[:3] == (2026, 12, 24)  # data preservada (UTC ou local, mesma data)


@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_search_invalid_date_falls_back(mock_ts, mock_earth, mock_location, auth_client):
    """Data/hora inválida não rebenta: o planeador volta ao instante atual."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 12.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/?data=banana&hora=99:99")
    assert response.status_code == 200
    assert "A mostrar objetos visíveis em" not in response.data.decode()


@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_data(mock_ts, mock_earth, mock_location, auth_client):
    # Mock location
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc

    # Mock observer and altaz
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer

    mock_altaz = MagicMock()
    mock_altaz.degrees = 30.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/chart/Polaris")
    assert response.status_code == 200
    data = response.get_json()
    assert data["object"] == "Polaris"
    assert len(data["labels"]) == 13
    assert len(data["altitudes"]) == 13
    assert data["altitudes"][0] == 30.0
