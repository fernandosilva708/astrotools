# SPDX-License-Identifier: GPL-2.0-only
from datetime import UTC, datetime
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
def test_weather_api_data_erro_retorna_chave_i18n(mock_safe_get, client, app):
    """Falha na busca meteorológica devolve 500 com error_key traduzível.

    Garante o contrato com weather.js: o cliente mostra t(error_key) quando
    disponível; sem a chave, usaria a fallback PT em "error".
    """
    with app.app_context():
        u = User(username="meteo_fail", email="fail@example.com")
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()

    mock_safe_get.side_effect = ConnectionError("sem rede")
    client.post("/auth/login", data={"username": "meteo_fail", "password": "pass123"})
    with patch("app.weather.routes.ExternalCacheService.get", return_value=None):
        resp = client.get("/weather/api_data")
    assert resp.status_code == 500
    data = resp.get_json()
    assert data["error_key"] == "weather_fetch_error"
    assert "meteorológicos" in data["error"]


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
    # Chaves i18n dos rótulos (traduzíveis no cliente).
    assert f0["seeing_key"] == "seeing_good"
    assert f0["transparency_key"] == "transparency_excellent"
    assert f0["status"] == "Céu Limpo"
    assert f0["status_key"] == "weather_sky_clear"

    # O pedido à API inclui os campos novos para seeing/transparência.
    params = mock_safe_get.call_args.kwargs["params"]
    assert "wind_speed_120m" in params["hourly"]
    assert "wind_speed_180m" in params["hourly"]
    assert "visibility" in params["hourly"]


def _payload_horario(times, n):
    """Payload Open-Meteo mínimo com ``n`` entradas por campo."""
    return {
        "hourly": {
            "time": times,
            "temperature_2m": [10.0 + i for i in range(n)],
            "relative_humidity_2m": [60] * n,
            "pressure_msl": [1015.0] * n,
            "dew_point_2m": [5.0] * n,
            "wind_speed_10m": [6.0] * n,
            "cloud_cover": [10] * n,
        }
    }


@patch("app.weather.routes.safe_get")
def test_weather_api_data_ignora_timestamps_invalidos_e_converte_tz(mock_safe_get, client, app):
    """Timestamps inválidos são ignorados e os com fuso são convertidos para UTC."""
    from datetime import timedelta

    with app.app_context():
        u = User(username="meteo_tz", email="meteo_tz@example.com")
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()

    agora = datetime.now(UTC)
    futuro_com_tz = (agora + timedelta(hours=1)).isoformat()  # "+00:00"
    futuro_sem_tz = (agora.replace(tzinfo=None) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:00")

    mock_resp = MagicMock()
    mock_resp.json.return_value = _payload_horario(["banana", futuro_com_tz, futuro_sem_tz], 3)
    mock_safe_get.return_value = mock_resp

    client.post("/auth/login", data={"username": "meteo_tz", "password": "pass123"})
    resp = client.get("/weather/api_data")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data is not None
    # "banana" é descartado; os dois timestamps válidos entram na previsão.
    assert len(data["forecast"]) == 2


def test_weather_api_data_cache_com_data_sem_fuso(client, app):
    """Um cache antigo sem tzinfo em ``last_update`` é tratado como UTC."""
    from datetime import timedelta

    from app.jobs import ExternalCacheService

    with app.app_context():
        u = User(username="meteo_cache", email="meteo_cache@example.com")
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()

    futuro = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
    with app.app_context():
        ExternalCacheService.set(
            "weather:38.722:-9.139",
            {
                "data": _payload_horario([futuro], 1),
                "last_update": "2026-12-25T10:00:00",  # sem tzinfo
            },
            ttl_seconds=900,
        )

    client.post("/auth/login", data={"username": "meteo_cache", "password": "pass123"})
    resp = client.get("/weather/api_data")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data is not None
    assert data["cached"] is True
    assert data["last_update"] == "2026-12-25T10:00:00"


@patch("app.weather.routes.safe_get")
def test_weather_api_data_segunda_busca_actualiza_config_existente(mock_safe_get, client, app):
    """Com a cache expirada, uma nova busca actualiza o SystemSetting existente."""
    from datetime import UTC, timedelta

    from app.models import ExternalCache, SystemSetting

    with app.app_context():
        u = User(username="meteo_cfg", email="meteo_cfg@example.com")
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()

    futuro = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
    mock_resp = MagicMock()
    mock_resp.json.return_value = _payload_horario([futuro], 1)
    mock_safe_get.return_value = mock_resp

    client.post("/auth/login", data={"username": "meteo_cfg", "password": "pass123"})
    resp1 = client.get("/weather/api_data")
    assert resp1.status_code == 200
    assert mock_safe_get.call_count == 1

    # Expira a cache para forçar uma nova busca à API.
    with app.app_context():
        entry = ExternalCache.query.first()
        assert entry is not None
        entry.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.session.commit()

    resp2 = client.get("/weather/api_data")
    assert resp2.status_code == 200
    assert resp2.get_json() is not None
    assert resp2.get_json()["cached"] is False
    assert mock_safe_get.call_count == 2

    with app.app_context():
        config = SystemSetting.query.filter_by(key="WEATHER_LAST_UPDATE").first()
        assert config is not None
        # Uma única linha: a existente foi actualizada, não duplicada.
        assert SystemSetting.query.filter_by(key="WEATHER_LAST_UPDATE").count() == 1
