# SPDX-License-Identifier: GPL-2.0-only
"""Testes do suporte a satélites além da ISS (R2-7).

Cobre o serviço (`list_satellites`, `get_satellite`, `get_iss`) com ficheiros
TLE reais em cache e as rotas `/ephemeris/satellites` e
`/ephemeris/calculate_satellite`.
"""

from __future__ import annotations

import math
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.models import User

# TLE válido no formato de 3 linhas aceito pelo skyfield.tle_file (mesmo
# padrão usado em tests/test_etapa3.py).
STATIONS_TLE = (
    "ISS (ZARYA)\n"
    "1 25544U 98067A   26200.50000000  .00016717  00000-0  10270-3 0  9005\n"
    "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537\n"
    "CSS (TIANHE)\n"
    "1 25767U 99025A   26200.50000000  .00016717  00000-0  10270-3 0  9004\n"
    "2 25767  41.4716 247.4627 0006703 130.5360 325.0288 15.72125391563536\n"
)


@pytest.fixture
def auth_client(client, app):
    """Cliente autenticado para as rotas de efemérides."""
    with app.app_context():
        user = User(username="sat_user", email="sat@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()

    client.post("/auth/login", data={"username": "sat_user", "password": "password123"})
    return client


@pytest.fixture
def stations_cache(tmp_path, monkeypatch):
    """Cache local de TLEs com o grupo stations (ISS + CSS Tianhe)."""
    import app.ephemeris.service as service

    monkeypatch.setattr(service, "DATA_PATH", str(tmp_path))
    (tmp_path / "stations.txt").write_text(STATIONS_TLE, encoding="ascii")
    return tmp_path


# ---------------------------------------------------------------------------
# Serviço
# ---------------------------------------------------------------------------
def test_list_satellites_returns_sorted_names(stations_cache):
    """Lista os nomes dos satélites do cache local, ordenados."""
    import app.ephemeris.service as service

    with patch.object(service.loader, "download", side_effect=AssertionError("em cache")):
        names = service.list_satellites()
    assert names == ["CSS (TIANHE)", "ISS (ZARYA)"]


def test_get_satellite_case_insensitive(stations_cache):
    """A pesquisa por satélite ignora maiúsculas/minúsculas e espaços."""
    import app.ephemeris.service as service

    with patch.object(service.loader, "download", side_effect=AssertionError("em cache")):
        assert service.get_satellite("css (tianhe)") is not None
        assert service.get_satellite("  ISS (ZARYA)  ") is not None


def test_get_satellite_unknown_returns_none(stations_cache):
    """Satélite inexistente ou nome vazio devolvem None."""
    import app.ephemeris.service as service

    with patch.object(service.loader, "download", side_effect=AssertionError("em cache")):
        assert service.get_satellite("satelite_inexistente") is None
        assert service.get_satellite("") is None


def test_get_iss_delegates_to_stations_group(stations_cache):
    """get_iss continua a devolver a ISS (Zarya) a partir do grupo stations."""
    import app.ephemeris.service as service

    with patch.object(service.loader, "download", side_effect=AssertionError("em cache")):
        iss = service.get_iss()
    assert iss is not None
    assert iss.name == "ISS (ZARYA)"


def test_stations_download_failure_without_cache_is_safe(tmp_path, monkeypatch):
    """Sem cache e com falha de download, as funções devolvem resultados vazios."""
    import app.ephemeris.service as service

    monkeypatch.setattr(service, "DATA_PATH", str(tmp_path))
    with patch.object(service.loader, "download", side_effect=OSError("sem rede")):
        assert service.list_satellites() == []
        assert service.get_satellite("ISS (ZARYA)") is None
        assert service.get_iss() is None


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------
def test_satellites_page_lists_satellites(auth_client):
    """A página /ephemeris/satellites apresenta os satélites do grupo."""
    with patch(
        "app.ephemeris.routes.list_satellites", return_value=["CSS (TIANHE)", "ISS (ZARYA)"]
    ):
        response = auth_client.get("/ephemeris/satellites")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "CSS (TIANHE)" in html
    assert "ISS (ZARYA)" in html
    assert "btn-calc-satellite" in html


def test_satellites_page_empty_state(auth_client):
    """Sem satélites disponíveis a página mostra o estado vazio."""
    with patch("app.ephemeris.routes.list_satellites", return_value=[]):
        response = auth_client.get("/ephemeris/satellites")
    assert response.status_code == 200
    assert "eph_satellites_empty" in response.get_data(as_text=True)


def test_satellites_page_requires_login(client):
    """A página de satélites exige autenticação."""
    response = client.get("/ephemeris/satellites")
    assert response.status_code in (302, 401)


@patch("app.ephemeris.routes.get_satellite")
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.earth")
def test_calculate_satellite_success(mock_earth, mock_planets, mock_get_satellite, auth_client):
    """Calcula a distância satélite-corpo no frame geocêntrico."""
    mock_sat = MagicMock()
    mock_sat.at.return_value.position.au = [1.0, 1.0, 1.0]
    mock_get_satellite.return_value = mock_sat

    mock_mars = MagicMock()
    mock_mars.at.return_value.position.au = [2.0, 2.5, 3.0]
    mock_planets.__getitem__.return_value = mock_mars
    mock_earth.at.return_value.position.au = [0.5, 0.5, 0.5]

    response = auth_client.post(
        "/ephemeris/calculate_satellite",
        json={"satellite": "CSS (TIANHE)", "target": "mars"},
    )
    assert response.status_code == 200
    data = response.get_json()
    assert data["status"] == "success"
    # Marte geocêntrico = [1.5, 2.0, 2.5]; diferença para o satélite = [-0.5, -1.0, -1.5].
    assert data["distance_au"] == f"{math.sqrt(3.5):.4f}"
    mock_get_satellite.assert_called_once_with("CSS (TIANHE)")


@patch("app.ephemeris.routes.get_satellite")
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.earth")
def test_calculate_satellite_defaults_to_iss(
    mock_earth, mock_planets, mock_get_satellite, auth_client
):
    """Sem campo ``satellite`` o cálculo usa a ISS por predefinição."""
    mock_sat = MagicMock()
    mock_sat.at.return_value.position.au = [1.0, 1.0, 1.0]
    mock_get_satellite.return_value = mock_sat
    mock_planets.__getitem__.return_value = MagicMock(
        at=MagicMock(return_value=MagicMock(position=MagicMock(au=[1.0, 1.0, 1.0])))
    )
    mock_earth.at.return_value.position.au = [1.0, 1.0, 1.0]

    response = auth_client.post("/ephemeris/calculate_satellite", json={"target": "moon"})
    assert response.status_code == 200
    mock_get_satellite.assert_called_once_with("ISS (ZARYA)")


@patch("app.ephemeris.routes.get_satellite", return_value=None)
def test_calculate_satellite_unknown_satellite(mock_get_satellite, auth_client):
    """Satélite inexistente devolve erro 400."""
    response = auth_client.post(
        "/ephemeris/calculate_satellite",
        json={"satellite": "NAO-EXISTE", "target": "mars"},
    )
    assert response.status_code == 400
    assert response.get_json()["status"] == "error"


@patch("app.ephemeris.routes.get_satellite")
def test_calculate_satellite_unknown_target(mock_get_satellite, auth_client):
    """Corpo celeste inválido devolve erro 400."""
    mock_get_satellite.return_value = MagicMock()
    response = auth_client.post(
        "/ephemeris/calculate_satellite",
        json={"satellite": "ISS (ZARYA)", "target": "objeto_invalido"},
    )
    assert response.status_code == 400
    assert response.get_json()["status"] == "error"


def test_calculate_satellite_requires_login(client):
    """O endpoint de cálculo de satélites exige autenticação."""
    response = client.post("/ephemeris/calculate_satellite", json={"target": "mars"})
    assert response.status_code in (302, 401)
