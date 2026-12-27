# SPDX-License-Identifier: GPL-2.0-only
"""Testes das condições meteorológicas históricas nos detalhes do diário.

A API Archive do Open-Meteo é simulada (``safe_get`` em
``app.weather.history``): os testes cobrem a extração da hora mais próxima,
o cache persistente, a degradação graciosa em falhas e a omissão da secção
quando não há data de observação.
"""

from datetime import datetime
from unittest.mock import MagicMock, patch

from app import db
from app.models import Observation, User
from app.weather.history import fetch_observation_weather

_PAYLOAD = {
    "hourly": {
        "time": ["2026-12-20T22:00", "2026-12-20T23:00", "2027-01-20T00:00"],
        "cloud_cover": [40, 20, 90],
        "temperature_2m": [5.2, 4.8, 1.1],
        "wind_speed_10m": [12.3, 10.1, 30.0],
        "relative_humidity_2m": [70, 75, 55],
    }
}


def _fake_response(payload=None):
    resp = MagicMock()
    resp.json.return_value = payload if payload is not None else _PAYLOAD
    return resp


def _create_obs(app, username, observed_at):
    with app.app_context():
        user = User(username=username, email=f"{username}@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        obs = Observation(target="M31", observed_at=observed_at, user_id=user.id)
        db.session.add(obs)
        db.session.commit()
        return user.username, obs.id


# -- módulo app.weather.history --------------------------------------------------


def test_fetch_extracts_nearest_hour(app):
    """Escolhe a hora horária mais próxima do instante observado."""
    with app.app_context():
        with patch("app.weather.history.safe_get") as mock_get:
            mock_get.return_value = _fake_response()
            info = fetch_observation_weather(datetime(2026, 12, 20, 23, 15), 38.7, -9.1)
    assert info == {
        "temperature": 4.8,
        "clouds": 20,
        "wind": 10.1,
        "humidity": 75,
    }
    # Pedido à API com o dia da observação (UTC) e as variáveis horárias.
    params = mock_get.call_args.kwargs["params"]
    assert params["start_date"] == "2026-12-20"
    assert params["end_date"] == "2026-12-20"
    assert "temperature_2m" in params["hourly"]


def test_fetch_sem_data_devolve_none():
    """Sem instante de observação não há pedido nem resultado."""
    assert fetch_observation_weather(None, 38.7, -9.1) is None


def test_fetch_usa_cache(app):
    """A segunda consulta do mesmo dia/localização serve do cache (1 pedido)."""
    with app.app_context():
        with patch("app.weather.history.safe_get") as mock_get:
            mock_get.return_value = _fake_response()
            first = fetch_observation_weather(datetime(2026, 12, 20, 23, 0), 38.7, -9.1)
            second = fetch_observation_weather(datetime(2026, 12, 20, 23, 30), 38.7, -9.1)
    assert first is not None and second is not None
    assert mock_get.call_count == 1


def test_fetch_em_falha_devolve_none(app):
    """Falha de rede/API devolve None (degradação graciosa, nunca rebenta)."""
    with app.app_context():
        with patch("app.weather.history.safe_get", side_effect=Exception("sem rede")):
            info = fetch_observation_weather(datetime(2026, 12, 20, 23, 0), 38.7, -9.1)
    assert info is None


def test_fetch_resposta_inesperada_devolve_none(app):
    """Payload sem ``hourly`` não enche o cache e devolve None."""
    with app.app_context():
        with patch("app.weather.history.safe_get") as mock_get:
            mock_get.return_value = _fake_response({"error": "dados em falta"})
            info = fetch_observation_weather(datetime(2026, 12, 20, 23, 0), 38.7, -9.1)
    assert info is None


# -- página de detalhes ----------------------------------------------------------


def test_details_page_mostra_meteorologia(client, app):
    """A página de detalhes mostra as condições no instante da observação."""
    username, obs_id = _create_obs(app, "weather_obs", datetime(2026, 12, 20, 23, 15))
    client.post("/auth/login", data={"username": username, "password": "pass123"})
    with patch("app.weather.history.safe_get") as mock_get:
        mock_get.return_value = _fake_response()
        resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'data-i18n="obs_detail_weather_title"' in body
    assert "4.8" in body  # temperatura à hora mais próxima (23:00)
    assert 'data-i18n="weather_clouds"' in body
    assert 'data-i18n="weather_wind"' in body
    assert 'data-i18n="weather_humidity"' in body


def test_details_page_sem_meteorologia_em_falha(client, app):
    """Falha da API não rebenta a página: secção omitida."""
    username, obs_id = _create_obs(app, "weather_falha", datetime(2026, 12, 20, 23, 0))
    client.post("/auth/login", data={"username": username, "password": "pass123"})
    with patch("app.weather.history.safe_get", side_effect=Exception("sem rede")):
        resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert "obs_detail_weather_title" not in resp.get_data(as_text=True)


def test_details_page_sem_data_omite_meteorologia(client, app):
    """Sem data de observação a secção meteorológica é omitida."""
    username, obs_id = _create_obs(app, "weather_sem_data", None)
    client.post("/auth/login", data={"username": username, "password": "pass123"})
    with patch("app.weather.history.safe_get") as mock_get:
        resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert "obs_detail_weather_title" not in resp.get_data(as_text=True)
    # Sem data não se chega a pedir à API.
    mock_get.assert_not_called()
