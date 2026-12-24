# SPDX-License-Identifier: GPL-2.0-only
from datetime import datetime
from unittest.mock import MagicMock, patch

from app import db
from app.models import User


def test_weather_index_page(client, app):
    """Testa o carregamento da página de meteorologia."""
    with app.app_context():
        u = User(username="astro_weather", email="weather@example.com")
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()

    # Redireciona para login se não autenticado
    resp = client.get("/weather/")
    assert resp.status_code == 302

    client.post("/auth/login", data={"username": "astro_weather", "password": "pass123"})
    resp = client.get("/weather/")
    assert resp.status_code == 200


@patch("app.weather.routes.safe_get")
def test_weather_api_data_mock(mock_safe_get, client, app):
    """Testa o endpoint api_data com resposta simulada da API Open-Meteo."""
    with app.app_context():
        u = User(username="meteo_user", email="meteo@example.com")
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()

    from datetime import timedelta

    future_time = (datetime.now() + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")

    # Estrutura simulada da resposta Open-Meteo
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "hourly": {
            "time": [future_time],
            "temperature_2m": [15.2],
            "relative_humidity_2m": [65],
            "pressure_msl": [1018.4],
            "dew_point_2m": [8.5],
            "wind_speed_10m": [7.2],
            "cloud_cover": [5],
        }
    }
    mock_safe_get.return_value = mock_resp

    client.post("/auth/login", data={"username": "meteo_user", "password": "pass123"})
    resp = client.get("/weather/api_data")
    assert resp.status_code == 200

    data = resp.get_json()
    assert "forecast" in data
    assert len(data["forecast"]) == 1
    f0 = data["forecast"][0]
    assert f0["temp"] == "15.2°C"
    assert f0["humidity"] == "65%"
    assert f0["seeing"] == "Bom"
    assert f0["transparency"] == "Excelente"
    assert f0["status"] == "Céu Limpo"

    # O pedido à API inclui os campos novos para seeing/transparência.
    params = mock_safe_get.call_args.kwargs["params"]
    assert "wind_speed_120m" in params["hourly"]
    assert "wind_speed_180m" in params["hourly"]
    assert "visibility" in params["hourly"]
