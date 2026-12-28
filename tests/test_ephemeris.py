# SPDX-License-Identifier: GPL-2.0-only
import math
import re
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.models import Observation, User


@pytest.fixture
def auth_client(client, app):
    """Fixture para fornecer um cliente autenticado."""
    with app.app_context():
        user = User(username="testuser", email="test@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()

    # Efetuar login
    client.post("/auth/login", data={"username": "testuser", "password": "password123"})
    return client


@pytest.fixture
def admin_client(client, app):
    """Fixture para fornecer um cliente autenticado com privilégios de admin."""
    with app.app_context():
        user = User(username="adminuser", email="admin@example.com", is_admin=True)
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()

    client.post("/auth/login", data={"username": "adminuser", "password": "password123"})
    return client


def test_ephemeris_requires_login(client):
    """Verifica se o acesso às páginas requer autenticação."""
    response = client.get("/ephemeris/")
    assert response.status_code == 302
    assert "/auth/login" in response.headers["Location"]

    response = client.get("/ephemeris/iss")
    assert response.status_code == 302


def test_ephemeris_pages_load(auth_client):
    """Verifica se as páginas principais carregam com sucesso após autenticação."""
    response = auth_client.get("/ephemeris/")
    assert response.status_code == 200
    assert b"Efem" in response.data
    # A página da ISS não tem item próprio na nav: o índice de efemérides é o
    # ponto de entrada (descobribilidade da página implementada em R2-2).
    assert b"/ephemeris/iss" in response.data

    response = auth_client.get("/ephemeris/iss")
    assert response.status_code == 200
    assert b"ISS" in response.data
    # Cartão de passagens da ISS (ciclo 29): botão e contentor de resultados.
    assert b"btn-calc-passes" in response.data
    assert b"passes-results" in response.data


def test_ephemeris_index_datalist_sugestoes(auth_client, app):
    """O campo alvo sugere corpos suportados e alvos já observados (ciclo 31).

    O datalist mistura os nomes canónicos de SUGGESTED_TARGET_NAMES (grafia PT,
    que o resolver passou a aceitar via PLANET_ALIASES) com os alvos das
    observações anteriores do utilizador, sem duplicados.
    """
    with app.app_context():
        user = User.query.filter_by(username="testuser").first()
        assert user is not None
        # Alvo já observado: tem de aparecer no datalist.
        db.session.add(
            Observation(
                target="NGC 7000", observed_at=datetime(2026, 12, 1, 22, 0), user_id=user.id
            )
        )
        # Alvo duplicado (diferença de maiúsculas): não deve duplicar.
        db.session.add(
            Observation(target="m42", observed_at=datetime(2026, 11, 1, 22, 0), user_id=user.id)
        )
        db.session.commit()

    response = auth_client.get("/ephemeris/")
    assert response.status_code == 200
    assert b'list="eph-target-suggestions"' in response.data
    assert b'id="eph-target-suggestions"' in response.data
    # Corpo canónico sugerido e alvo já observado.
    assert b'<option value="Marte">' in response.data
    assert b'<option value="NGC 7000">' in response.data
    # "m42" observado colapsa com a sugestão canónica "M42" (uma só vez).
    assert response.data.count(b'<option value="M42">') == 1


def test_ephemeris_index_datalist_inclui_catalogo_messier(auth_client):
    """O datalist sugere os 110 objetos Messier (catálogo partilhado ``app.catalog``),
    além dos corpos do kernel e da ISS — cada um uma única vez (ciclo 37)."""
    response = auth_client.get("/ephemeris/")
    assert response.status_code == 200
    html = response.data.decode()
    # Amostras do catálogo Messier presentes no datalist.
    for nome in ("M1", "M13", "M42", "M110"):
        assert f'<option value="{nome}">' in html
    # Todos os 110 Messier sugeridos, sem duplicados (padrão "M<digit>").
    messier_opts = re.findall(r'<option value="(M\d+)">', html)
    assert len(messier_opts) == 110
    assert len(set(messier_opts)) == 110


@patch("app.ephemeris.routes.earth")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_solar_system(mock_get_body, mock_ts, mock_earth, auth_client):
    """Testa o cálculo para um corpo do sistema solar."""

    mock_body = MagicMock()
    mock_get_body.return_value = (mock_body, "planet")

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer

    mock_astrometric = MagicMock()
    mock_observer.at().observe.return_value = mock_astrometric

    mock_altaz = MagicMock()
    mock_altaz.degrees = 45.0
    mock_distance = MagicMock()
    mock_distance.au = 1.5
    mock_astrometric.apparent().altaz.return_value = (mock_altaz, mock_altaz, mock_distance)

    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_astrometric.apparent().radec.return_value = (mock_ra, mock_dec, None)

    response = auth_client.post(
        "/ephemeris/calculate",
        json={
            "target": "Mars",
            "lat": 38.7169,
            "lon": -9.1395,
            "elevation": 0,
            "date": "2026-06-28",
        },
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["status"] == "success"
    assert data["target"] == "mars"
    assert "ra" in data
    assert "dec" in data
    assert "alt" in data
    assert "az" in data
    assert "AU" in data["distance"]


@patch("app.ephemeris.routes.earth")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_inclui_masa_de_aire(mock_get_body, mock_ts, mock_earth, auth_client):
    """Com o alvo acima do horizonte o payload inclui a masa de aire (Kasten-Young)."""
    mock_body = MagicMock()
    mock_get_body.return_value = (mock_body, "planet")

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer

    mock_astrometric = MagicMock()
    mock_observer.at().observe.return_value = mock_astrometric

    mock_altaz = MagicMock()
    mock_altaz.degrees = 45.0
    mock_distance = MagicMock()
    mock_distance.au = 1.5
    mock_astrometric.apparent().altaz.return_value = (mock_altaz, mock_altaz, mock_distance)

    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_astrometric.apparent().radec.return_value = (mock_ra, mock_dec, None)

    response = auth_client.post(
        "/ephemeris/calculate",
        json={"target": "Mars", "lat": 38.7169, "lon": -9.1395, "date": "2026-06-28"},
    )

    assert response.status_code == 200
    data = response.get_json()
    # Kasten-Young a 45°: 1 / (sin 45° + 0.50572·51.08⁻¹·⁶³⁶⁴) ≈ 1.41
    assert data["airmass"] == "1.41"


@patch("app.ephemeris.routes.earth")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_abaixo_do_horizonte_omite_masa_de_aire(
    mock_get_body, mock_ts, mock_earth, auth_client
):
    """Com o alvo abaixo do horizonte o campo de masa de aire é omitido."""
    mock_body = MagicMock()
    mock_get_body.return_value = (mock_body, "planet")

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer

    mock_astrometric = MagicMock()
    mock_observer.at().observe.return_value = mock_astrometric

    mock_altaz = MagicMock()
    mock_altaz.degrees = -5.0
    mock_distance = MagicMock()
    mock_distance.au = 1.5
    mock_astrometric.apparent().altaz.return_value = (mock_altaz, mock_altaz, mock_distance)

    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_astrometric.apparent().radec.return_value = (mock_ra, mock_dec, None)

    response = auth_client.post(
        "/ephemeris/calculate",
        json={"target": "Mars", "lat": 38.7169, "lon": -9.1395, "date": "2026-06-28"},
    )

    assert response.status_code == 200
    data = response.get_json()
    assert "airmass" not in data


@patch("app.ephemeris.routes.earth")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_catalog(mock_get_body, mock_ts, mock_earth, auth_client):
    """Testa o cálculo para um objeto do catálogo estelar."""

    mock_body = MagicMock()
    mock_get_body.return_value = (mock_body, "star")

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer

    mock_astrometric = MagicMock()
    mock_observer.at().observe.return_value = mock_astrometric

    mock_altaz = MagicMock()
    mock_altaz.degrees = 45.0
    mock_distance = MagicMock()
    mock_distance.au = 1.5
    mock_astrometric.apparent().altaz.return_value = (mock_altaz, mock_altaz, mock_distance)

    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_astrometric.apparent().radec.return_value = (mock_ra, mock_dec, None)

    response = auth_client.post(
        "/ephemeris/calculate",
        json={
            "target": "M31",
            "lat": 38.7169,
            "lon": -9.1395,
            "elevation": 0,
            "date": "2026-06-28",
        },
    )
    assert response.status_code == 200
    data = response.get_json()
    assert data["status"] == "success"
    assert "m31" in data["target"]
    assert "ra" in data
    assert "dec" in data
    # Estrelas fixas/DSOs não têm distância física: o campo é omitsso
    # (o Skyfield devolveria um valor sem sentido para objetos sem efemérides).
    assert "distance" not in data


@patch("app.ephemeris.routes.get_body_object", return_value=(None, None))
def test_ephemeris_calculate_invalid_target(mock_get_body, auth_client):
    """Testa o erro ao fornecer um alvo inexistente."""
    response = auth_client.post(
        "/ephemeris/calculate",
        json={"target": "ObjetoInexistente123", "lat": 38.7169, "lon": -9.1395},
    )
    assert response.status_code == 404
    data = response.get_json()
    assert data["status"] == "error"


@patch("app.ephemeris.routes.get_iss")
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_iss(mock_earth, mock_planets, mock_get_iss, auth_client):
    """Calcula a distância ISS-corpo depois de converter o corpo para geocêntrico."""

    mock_iss = MagicMock()
    mock_iss.at.return_value.position.au = [1.0, 1.0, 1.0]
    mock_get_iss.return_value = mock_iss

    mock_mars = MagicMock()
    mock_mars.at.return_value.position.au = [2.0, 2.5, 3.0]
    mock_planets.__getitem__.return_value = mock_mars
    mock_earth.at.return_value.position.au = [0.5, 0.5, 0.5]

    response = auth_client.post("/ephemeris/calculate_iss", json={"target": "mars"})
    assert response.status_code == 200
    data = response.get_json()
    assert data["status"] == "success"
    # Marte geocêntrico = [1.5, 2.0, 2.5]; diferença para a ISS = [-0.5, -1.0, -1.5].
    assert data["distance_au"] == f"{math.sqrt(3.5):.4f}"


@patch("app.ephemeris.routes.get_iss", return_value=None)
def test_ephemeris_calculate_iss_invalid_target(mock_get_iss, auth_client):
    """Testa o cálculo com alvo inválido para a ISS."""
    response = auth_client.post("/ephemeris/calculate_iss", json={"target": "objeto_invalido"})
    assert response.status_code == 400
    data = response.get_json()
    assert data["status"] == "error"
    assert data["error_key"] == "eph_iss_not_found"


@patch("app.ephemeris.routes.loader")
@patch("app.ephemeris.routes.update_mpc_data", return_value=True)
@patch("app.ephemeris.routes.update_de440_kernel")
def test_update_ephemeris_local(mock_update_kernel, mock_mpc, mock_loader, admin_client):
    """O endpoint valida o kernel recebido antes de reportar sucesso."""
    response = admin_client.post("/ephemeris/update_ephemeris")
    assert response.status_code == 200
    data = response.get_json()
    assert data["status"] == "success"
    assert data["results"]["ephem"] is True
    assert data["results"]["tle"] is True
    assert data["results"]["mpc"] is True
    mock_update_kernel.assert_called_once_with(mock_loader)


def test_update_ephemeris_requires_admin(auth_client):
    """Utilizadores não-admin não podem atualizar os ficheiros partilhados de efemérides."""
    response = auth_client.post("/ephemeris/update_ephemeris")
    assert response.status_code == 403


# -- /calculate: coordenadas, datas e ramos de erro ------------------------------


@patch("app.ephemeris.routes.get_body_object", return_value=(None, None))
def test_ephemeris_calculate_coordenadas_invalidas(mock_get_body, auth_client):
    """Latitude/longitude/altitude fora de intervalo devolvem 400."""
    for payload, campo in (
        ({"lat": 95.0, "lon": 0}, "latitude"),
        ({"lat": 0, "lon": -181}, "longitude"),
        ({"lat": 0, "lon": 0, "elevation": -600}, "altitude"),
    ):
        resp = auth_client.post("/ephemeris/calculate", json={"target": "mars", **payload})
        assert resp.status_code == 400
        assert campo in resp.get_json()["message"]


@patch("app.ephemeris.routes.get_body_object", return_value=(None, None))
def test_ephemeris_calculate_valor_nao_numerico(mock_get_body, auth_client):
    """Um valor não numérico na latitude devolve 400 com mensagem clara."""
    resp = auth_client.post("/ephemeris/calculate", json={"target": "mars", "lat": "banana"})
    assert resp.status_code == 400
    assert "latitude" in resp.get_json()["message"]


@patch("app.ephemeris.routes.earth")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_data_com_fuso_converte_utc(
    mock_get_body, mock_ts, mock_earth, auth_client
):
    """Data com fuso horário é convertida para UTC antes do cálculo."""
    mock_get_body.return_value = (MagicMock(), "planet")
    mock_ts.utc.return_value = MagicMock()
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 10.0
    mock_dist = MagicMock()
    mock_dist.au = 1.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, mock_dist)
    mock_ra = MagicMock()
    mock_ra.hours = 1.0
    mock_dec = MagicMock()
    mock_dec.degrees = 2.0
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    # observer.at(t).observe(body).apparent() → mock_apparent.
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent
    resp = auth_client.post(
        "/ephemeris/calculate",
        json={"target": "mars", "date": "2026-06-28T12:00:00+02:00"},
    )
    assert resp.status_code == 200
    # 12:00+02:00 → 10:00 UTC.
    mock_ts.utc.assert_called_once_with(2026, 6, 28, 10, 0, 0)


@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_data_invalida(mock_get_body, auth_client):
    """Formato de data inválido devolve 400 com error_key traduzível."""
    mock_get_body.return_value = (MagicMock(), "planet")
    resp = auth_client.post("/ephemeris/calculate", json={"target": "mars", "date": "28-06-2026"})
    assert resp.status_code == 400
    body = resp.get_json()
    assert "data" in body["message"].lower()
    assert body["error_key"] == "eph_invalid_date"


@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_objeto_nao_suportado(mock_get_body, auth_client):
    """Objeto desconhecido devolve 404 com error_key traduzível."""
    mock_get_body.return_value = (None, None)
    resp = auth_client.post("/ephemeris/calculate", json={"target": "objeto_xyz"})
    assert resp.status_code == 404
    body = resp.get_json()
    assert body["error_key"] == "eph_unsupported_object"


@patch("app.ephemeris.routes.get_body_object", side_effect=Exception("falha"))
def test_ephemeris_calculate_erro_interno(mock_get_body, auth_client):
    """Falha inesperada no cálculo devolve 500 com error_key traduzível."""
    resp = auth_client.post("/ephemeris/calculate", json={"target": "mars"})
    assert resp.status_code == 500
    assert resp.get_json()["error_key"] == "eph_internal_error"


@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_ephemeris_indisponivel(mock_get_body, auth_client):
    """Sem kernel DE440 local devolve 503."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_get_body.side_effect = EphemerisDataUnavailable("kernel em falta")
    resp = auth_client.post("/ephemeris/calculate", json={"target": "mars"})
    assert resp.status_code == 503
    body = resp.get_json()
    assert "kernel" in body["message"]
    # Mensagem dinâmica do kernel: sem error_key (o cliente mostra o aviso
    # genérico "sem efemérides"), mantida em PT por desenho.
    assert "error_key" not in body


# -- /calculate: ramo satélite ----------------------------------------------------


@patch("app.ephemeris.routes.earth")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_satelite_usa_distancia_km(
    mock_get_body, mock_ts, mock_earth, auth_client
):
    """Satélites reportam distância em km (não em AU).

    O vector topocêntrico ``(body - topos).at(t)`` é um ICRF do skyfield 1.55:
    a altitude sai de ``.altaz(temperature_C=...)`` (com refacção) e NÃO de
    ``.apparent()`` (que só existe em posições astrométricas — ver a regressão
    em tests/test_satellite_passes.py).
    """
    mock_ts.utc.return_value = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 30.0
    mock_dist = MagicMock()
    mock_dist.km = 420.0
    mock_ra = MagicMock()
    mock_ra.hours = 5.0
    mock_dec = MagicMock()
    mock_dec.degrees = -10.0
    mock_topo = MagicMock()
    mock_topo.altaz.return_value = (mock_alt, mock_alt, mock_dist)
    mock_topo.radec.return_value = (mock_ra, mock_dec, None)
    mock_body = MagicMock()
    # Cadeia real: (body - topos).at(t) → ICRF com altaz/radec.
    mock_body.__sub__.return_value.at.return_value = mock_topo
    mock_get_body.return_value = (mock_body, "satellite")
    resp = auth_client.post("/ephemeris/calculate", json={"target": "iss"})
    assert resp.status_code == 200
    assert resp.get_json()["distance"] == "420.00 km"
    # Satélites têm passos irregulares: sem linhas de culminação no payload.
    assert "transit_time" not in resp.get_json()


# -- /calculate_iss e /calculate_satellite: ramos de erro -------------------------


def test_ephemeris_calculate_iss_ephemeris_indisponivel(auth_client):
    """Sem kernel DE440, o cálculo ISS devolve 503."""
    from app.ephemeris.service import EphemerisDataUnavailable

    with patch("app.ephemeris.routes.get_iss", return_value=MagicMock()):
        with patch("app.ephemeris.routes.planets") as mock_planets:
            mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel em falta")
            resp = auth_client.post("/ephemeris/calculate_iss", json={"target": "mars"})
    assert resp.status_code == 503
    assert "kernel" in resp.get_json()["message"]


def test_ephemeris_calculate_iss_erro_interno(auth_client):
    """Falha inesperada no cálculo ISS devolve 500."""
    with patch("app.ephemeris.routes.get_iss", return_value=MagicMock()):
        with patch("app.ephemeris.routes.planets") as mock_planets:
            mock_planets.__getitem__.side_effect = RuntimeError("falha")
            resp = auth_client.post("/ephemeris/calculate_iss", json={"target": "mars"})
    assert resp.status_code == 500
    assert resp.get_json()["error_key"] == "eph_iss_internal_error"


def test_ephemeris_calculate_satellite_erro_interno(auth_client):
    """Falha inesperada no cálculo de satélite devolve 500."""
    with patch("app.ephemeris.routes.get_satellite", return_value=MagicMock()):
        with patch("app.ephemeris.routes.planets") as mock_planets:
            mock_planets.__getitem__.side_effect = RuntimeError("falha")
            resp = auth_client.post("/ephemeris/calculate_satellite", json={"target": "mars"})
    assert resp.status_code == 500
    assert resp.get_json()["error_key"] == "eph_satellite_internal_error"


def test_ephemeris_calculate_satellite_alvo_invalido(auth_client):
    """Alvo fora do PLANET_KEYS devolve 400."""
    with patch("app.ephemeris.routes.get_satellite", return_value=MagicMock()):
        resp = auth_client.post("/ephemeris/calculate_satellite", json={"target": "nao-existe"})
    assert resp.status_code == 400
    assert resp.get_json()["error_key"] == "eph_satellite_not_found"


# -- /update_ephemeris: falhas parciais --------------------------------------------


@patch("app.ephemeris.routes.loader")
@patch("app.ephemeris.routes.update_mpc_data", return_value=False)
@patch("app.ephemeris.routes.update_de440_kernel")
def test_update_ephemeris_mpc_falha_reporta_erro(
    mock_update_kernel, mock_mpc, mock_loader, admin_client
):
    """Se o MPC não devolver dados, o erro é reportado mas o resto continua."""
    resp = admin_client.post("/ephemeris/update_ephemeris")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["results"]["mpc"] is False
    assert "mpc" in data["errors"]
    assert data["results"]["ephem"] is True


@patch("app.ephemeris.routes.loader")
@patch("app.ephemeris.routes.update_mpc_data", side_effect=RuntimeError("sem rede"))
@patch("app.ephemeris.routes.update_de440_kernel")
def test_update_ephemeris_excecao_mpc_capturada(
    mock_update_kernel, mock_mpc, mock_loader, admin_client
):
    """Uma exceção no MPC é capturada e reportada sem rebentar o endpoint."""
    resp = admin_client.post("/ephemeris/update_ephemeris")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["results"]["mpc"] is False
    assert "sem rede" in data["errors"]["mpc"]


@patch("app.ephemeris.routes.loader")
@patch("app.ephemeris.routes.update_mpc_data", return_value=True)
@patch("app.ephemeris.routes.update_de440_kernel", side_effect=RuntimeError(" disco cheio"))
def test_update_ephemeris_kernel_falha_e_tle_falha(
    mock_update_kernel, mock_mpc, mock_loader, admin_client
):
    """Falha no kernel e nos TLEs: apenas o MPC é marcado como atualizado."""
    mock_loader.download.side_effect = OSError("tle em falta")
    # download_delta_t/download_iers também falham (ramo de warning).
    mock_loader.download_delta_t.side_effect = OSError("delta-t")
    mock_loader.download_iers.side_effect = OSError("iers")
    resp = admin_client.post("/ephemeris/update_ephemeris")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["results"] == {"ephem": False, "tle": False, "mpc": True}
    assert (
        "kernel" in data["message"] or "MPC" in data["message"] or "mpc" in data["message"].lower()
    )


# -- ramos remanescentes -----------------------------------------------------------


@patch("app.ephemeris.routes.list_satellites")
def test_ephemeris_satellites_page(mock_list, auth_client):
    """A página de satélites lista o grupo stations da Celestrak."""
    mock_list.return_value = [{"name": "ISS (ZARYA)"}]
    resp = auth_client.get("/ephemeris/satellites")
    assert resp.status_code == 200
    assert b"ISS" in resp.data


@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_valueerror_no_ts(mock_get_body, mock_ts, auth_client):
    """Um ValueError em ``ts.utc`` (data fora de intervalo) devolve 400."""
    mock_get_body.return_value = (MagicMock(), "planet")
    mock_ts.utc.side_effect = ValueError("ano fora de intervalo")
    resp = auth_client.post("/ephemeris/calculate", json={"target": "mars"})
    assert resp.status_code == 400


@patch("app.ephemeris.routes.earth")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_satellite")
@patch("app.ephemeris.routes.calculate_iss_distance_au", return_value=0.5)
def test_ephemeris_calculate_satellite_sucesso(
    mock_dist, mock_get_sat, mock_ts, mock_earth, auth_client
):
    """Cálculo de satélite com sucesso devolve a distância em AU."""
    mock_get_sat.return_value = MagicMock()
    with patch("app.ephemeris.routes.planets") as mock_planets:
        mock_planets.__getitem__.return_value = MagicMock()
        resp = auth_client.post(
            "/ephemeris/calculate_satellite", json={"satellite": "NOAA 19", "target": "mars"}
        )
    assert resp.status_code == 200
    assert resp.get_json()["distance_au"] == "0.5000"


@patch("app.ephemeris.routes.earth")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_satellite")
def test_ephemeris_calculate_satellite_ephemeris_indisponivel(
    mock_get_sat, mock_ts, mock_earth, auth_client
):
    """Sem kernel DE440 o cálculo de satélite devolve 503."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_get_sat.return_value = MagicMock()
    with patch("app.ephemeris.routes.planets") as mock_planets:
        mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel em falta")
        resp = auth_client.post("/ephemeris/calculate_satellite", json={"target": "mars"})
    assert resp.status_code == 503


@patch("app.ephemeris.routes.loader")
@patch("app.ephemeris.routes.update_mpc_data", return_value=True)
@patch("app.ephemeris.routes.update_de440_kernel")
def test_update_ephemeris_delta_t_e_iers_falham_com_warning(
    mock_update_kernel, mock_mpc, mock_loader, admin_client
):
    """Kernel ok mas delta-t/iers em falha: apenas um warning, ephem = True."""
    mock_loader.download_delta_t.side_effect = OSError("delta-t indisponível")
    mock_loader.download_iers.side_effect = OSError("iers indisponível")
    resp = admin_client.post("/ephemeris/update_ephemeris")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["results"]["ephem"] is True
    assert data["results"]["tle"] is True


@patch("app.ephemeris.routes.loader")
@patch("app.ephemeris.routes.update_mpc_data", return_value=True)
@patch("app.ephemeris.routes.update_de440_kernel")
def test_update_ephemeris_erro_externo_devolve_500(
    mock_update_kernel, mock_mpc, mock_loader, admin_client
):
    """Se a resposta falhar na serialização, o endpoint devolve 500 controlado."""
    from flask import jsonify as real_jsonify

    # Primeira chamada (caminho de sucesso) rebenta; a segunda (erro) passa.
    with patch(
        "app.ephemeris.routes.jsonify",
        side_effect=[
            RuntimeError("falha"),
            real_jsonify({"status": "error", "message": "Erro interno ao atualizar efemérides."}),
        ],
    ):
        resp = admin_client.post("/ephemeris/update_ephemeris")
    assert resp.status_code == 500
    assert "interno" in resp.get_json()["message"]


def test_ephemeris_index_prefill_target(auth_client):
    """?target= pré-preenche o campo de alvo (chegando de links, ex.: diário)."""
    response = auth_client.get("/ephemeris/?target=M31")
    assert response.status_code == 200
    assert 'value="M31"' in response.data.decode()

    # Sem parâmetro o campo fica vazio (o placeholder continua visível).
    response2 = auth_client.get("/ephemeris/")
    assert response2.status_code == 200
    assert 'value=""' in response2.data.decode()

    # Autoescapagem: aspas não escapam do atributo value.
    response3 = auth_client.get('/ephemeris/?target=a"b')
    assert 'value="a&#34;b"' in response3.data.decode()


def test_ephemeris_index_campo_hora(auth_client):
    """O formulário tem campo de hora opcional traduzível (ciclo 33).

    Sem hora o servidor assume 00:00 UTC; com hora o cliente converte do fuso
    local para UTC ISO antes de enviar (ver ``ephemeris.js``).
    """
    response = auth_client.get("/ephemeris/")
    assert response.status_code == 200
    body = response.data.decode()
    assert 'id="time"' in body
    assert 'type="time"' in body
    # O rótulo é traduzível e reutiliza a chave existente eph_time.
    assert 'data-i18n="eph_time"' in body


# -- posição da Lua nos resultados do /calculate ---------------------------------


@patch("app.ephemeris.routes.moon_rise_set")
@patch("app.ephemeris.routes.moon_altaz", return_value=(35.5, 210.25))
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_inclui_posicao_da_lua(
    mock_earth,
    mock_ts,
    mock_get_body,
    mock_planets,
    mock_moon_altaz,
    mock_moon_rise_set,
    auth_client,
):
    """Quando há kernel e cálculo possível, o payload inclui moon_alt/moon_az
    e o nascer/pôr da Lua no fuso local."""
    mock_get_body.return_value = (MagicMock(), "star")
    mock_ts.utc.return_value = MagicMock()
    mock_planets.__getitem__.return_value = MagicMock()  # planets["moon"]
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.0
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=1.5))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent
    # 2026-01-15 21:30 UTC → Lisboa (UTC+0 no inverno) → "21:30".
    mock_rise = MagicMock()
    mock_rise.utc_datetime.return_value = datetime(2026, 1, 15, 21, 30, tzinfo=UTC)
    mock_set = MagicMock()
    mock_set.utc_datetime.return_value = datetime(2026, 1, 15, 9, 45, tzinfo=UTC)
    mock_moon_rise_set.return_value = (mock_rise, mock_set)

    resp = auth_client.post("/ephemeris/calculate", json={"target": "m42"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["moon_alt"] == "35.50°"
    assert data["moon_az"] == "210.25°"
    assert data["moon_rise"] == "21:30"
    assert data["moon_set"] == "09:45"
    mock_moon_altaz.assert_called_once()
    mock_moon_rise_set.assert_called_once()


@patch("app.ephemeris.routes.moon_rise_set", return_value=(None, None))
@patch("app.ephemeris.routes.moon_altaz", return_value=(35.5, 210.25))
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_lua_circumpolar_omite_naser_por(
    mock_earth,
    mock_ts,
    mock_get_body,
    mock_planets,
    mock_moon_altaz,
    mock_moon_rise_set,
    auth_client,
):
    """Lua sem cruzamento no período (circumpolar): position incluída, mas
    moon_rise/moon_set omitidos sem erro."""
    mock_get_body.return_value = (MagicMock(), "star")
    mock_ts.utc.return_value = MagicMock()
    mock_planets.__getitem__.return_value = MagicMock()  # planets["moon"]
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.0
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=1.5))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    resp = auth_client.post("/ephemeris/calculate", json={"target": "m42"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["moon_alt"] == "35.50°"
    assert "moon_rise" not in data
    assert "moon_set" not in data


@patch("app.ephemeris.routes.moon_phase_at")
@patch("app.ephemeris.routes.moon_altaz")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_alvo_lua_inclui_fase_e_iluminacao(
    mock_earth,
    mock_ts,
    mock_get_body,
    mock_moon_altaz,
    mock_moon_phase_at,
    auth_client,
):
    """Quando o alvo é a Lua (grafia PT), o payload inclui fase, iluminação e
    idade — e omite o bloco de posição da Lua, redundante (a Lua é o próprio
    alvo e a altitude/azimute/nascer/pôr já são os resultados principais)."""
    mock_get_body.return_value = (MagicMock(), "planet")
    mock_ts.utc.return_value = MagicMock()
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 44.5
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = -2.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=0.0026))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent
    mock_moon_phase_at.return_value = {
        "phase_name": "Gibosa Minguante",
        "phase_key": "moon_phase_waning_gibbous",
        "illumination": 86,
        "age_days": 21.4,
    }

    resp = auth_client.post(
        "/ephemeris/calculate",
        json={"target": "Lua", "date": "2026-12-28T23:30"},
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["moon_phase"] == "Gibosa Minguante"
    assert data["moon_phase_key"] == "moon_phase_waning_gibbous"
    assert data["moon_illumination"] == "86%"
    assert data["moon_age"] == "21.4"
    # O bloco de contaminação da Lua é omitido quando a Lua é o alvo.
    mock_moon_altaz.assert_not_called()
    assert "moon_alt" not in data
    assert "moon_rise" not in data
    # A fase é avaliada no instantâneo UTC naive pedido (23:30 sem fuso).
    moment = mock_moon_phase_at.call_args.args[0]
    assert moment.tzinfo is None
    assert (moment.year, moment.month, moment.day, moment.hour, moment.minute) == (
        2026,
        12,
        28,
        23,
        30,
    )


@patch("app.ephemeris.routes.moon_phase_at")
@patch("app.ephemeris.routes.moon_altaz")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_alvo_lua_falha_fase_omite_campos(
    mock_earth,
    mock_ts,
    mock_get_body,
    mock_moon_altaz,
    mock_moon_phase_at,
    auth_client,
):
    """Falha no cálculo da fase: os campos são omitidos sem rebentar a rota
    (degradação graciosa, mesmo padrão do bloco de posição da Lua)."""
    mock_get_body.return_value = (MagicMock(), "planet")
    mock_ts.utc.return_value = MagicMock()
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 44.5
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = -2.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=0.0026))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent
    mock_moon_phase_at.side_effect = RuntimeError("falha simulada")

    resp = auth_client.post("/ephemeris/calculate", json={"target": "moon"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert "moon_phase" not in data
    assert "moon_illumination" not in data
    # O bloco de posição também fica de fora (a Lua é o alvo).
    mock_moon_altaz.assert_not_called()


# -- estado do céu (altitude do Sol) nos resultados do /calculate ----------------


@patch("app.ephemeris.routes.moon_rise_set", return_value=(None, None))
@patch("app.ephemeris.routes.moon_altaz", return_value=(35.5, 210.25))
@patch("app.ephemeris.routes.altitude_of", return_value=-25.0)
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_inclui_estado_do_ceu(
    mock_earth,
    mock_ts,
    mock_get_body,
    mock_planets,
    mock_altitude_of,
    mock_moon_altaz,
    mock_moon_rise_set,
    auth_client,
):
    """Quando há kernel, o payload inclui a altitude do Sol e o estado do céu
    (noite astronómica a −25°), com rótulo PT e chave i18n traduzível."""
    mock_get_body.return_value = (MagicMock(), "star")
    mock_ts.utc.return_value = MagicMock()
    mock_planets.__getitem__.return_value = MagicMock()  # planets["sun"]/["moon"]
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.0
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=1.5))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    resp = auth_client.post("/ephemeris/calculate", json={"target": "m42"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["sky_alt"] == "-25.0°"
    assert data["sky_label"] == "Noite Astronómica"
    assert data["sky_key"] == "eph_sky_night"


@patch("app.ephemeris.routes.moon_rise_set", return_value=(None, None))
@patch("app.ephemeris.routes.moon_altaz", return_value=(35.5, 210.25))
@patch("app.ephemeris.routes.altitude_of", side_effect=RuntimeError("falha simulada"))
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_falha_sol_omite_estado_do_ceu(
    mock_earth,
    mock_ts,
    mock_get_body,
    mock_planets,
    mock_altitude_of,
    mock_moon_altaz,
    mock_moon_rise_set,
    auth_client,
):
    """Falha no cálculo solar: os campos sky_* são omitidos sem rebentar a
    rota (degradação graciosa, mesmo padrão do bloco da Lua)."""
    mock_get_body.return_value = (MagicMock(), "star")
    mock_ts.utc.return_value = MagicMock()
    mock_planets.__getitem__.return_value = MagicMock()
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.0
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=1.5))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    resp = auth_client.post("/ephemeris/calculate", json={"target": "m42"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert "sky_alt" not in data
    assert "sky_key" not in data


@patch("app.ephemeris.routes.altitude_of")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_satelite_omite_estado_do_ceu(
    mock_get_body, mock_ts, mock_altitude_of, auth_client
):
    """Satélites não têm observador topocêntrico no ramo próprio: o estado do
    céu fica de fora (tal como a culminação), sem calcular a altitude do Sol."""
    mock_ts.utc.return_value = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 30.0
    mock_dist = MagicMock()
    mock_dist.km = 420.0
    mock_topo = MagicMock()
    mock_topo.altaz.return_value = (mock_alt, mock_alt, mock_dist)
    mock_topo.radec.return_value = (MagicMock(hours=5.0), MagicMock(degrees=-10.0), None)
    mock_body = MagicMock()
    mock_body.__sub__.return_value.at.return_value = mock_topo
    mock_get_body.return_value = (mock_body, "satellite")
    resp = auth_client.post("/ephemeris/calculate", json={"target": "iss"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert "sky_key" not in data
    assert "sky_alt" not in data
    mock_altitude_of.assert_not_called()


@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_sem_kernel_omite_posicao_da_lua(
    mock_earth, mock_ts, mock_get_body, mock_planets, auth_client
):
    """Sem kernel DE440 (ou em falha), os campos da Lua são omitidos sem erro."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_get_body.return_value = (MagicMock(), "star")
    mock_ts.utc.return_value = MagicMock()
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel em falta")
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.0
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=1.5))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    resp = auth_client.post("/ephemeris/calculate", json={"target": "m42"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert "moon_alt" not in data
    assert "moon_az" not in data


# -- culminação (transito) nos resultados do /calculate --------------------------


@patch("app.ephemeris.routes.find_transit")
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_inclui_culminacao(
    mock_earth, mock_ts, mock_get_body, mock_planets, mock_find_transit, auth_client
):
    """Quando o cálculo succeeds, the payload includes transit_time/transit_alt."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_get_body.return_value = (MagicMock(), "star")
    mock_ts.utc.return_value = MagicMock()
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel em falta")
    # 2026-01-15 22:30 UTC → Lisboa (UTC+0 no inverno) → "22:30".
    mock_find_transit.return_value = (datetime(2026, 1, 15, 22, 30, tzinfo=UTC), 62.5)
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.0
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=1.5))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    resp = auth_client.post("/ephemeris/calculate", json={"target": "m42"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["transit_time"] == "22:30"
    assert data["transit_alt"] == "62.50°"
    mock_find_transit.assert_called_once()


@patch("app.ephemeris.routes.find_transit", return_value=(None, None))
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_sem_culminacao_omite_campos(
    mock_earth, mock_ts, mock_get_body, mock_planets, mock_find_transit, auth_client
):
    """Se o cálculo da culminação falhar, os campos são omitidos sem erro."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_get_body.return_value = (MagicMock(), "star")
    mock_ts.utc.return_value = MagicMock()
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel em falta")
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.0
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=1.5))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    resp = auth_client.post("/ephemeris/calculate", json={"target": "m42"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert "transit_time" not in data
    assert "transit_alt" not in data


# -- nascer/pôr do alvo nos resultados do /calculate ------------------------------


@patch("app.ephemeris.routes.find_rise_set")
@patch("app.ephemeris.routes.find_transit", return_value=(None, None))
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_inclui_naser_por(
    mock_earth, mock_ts, mock_get_body, mock_planets, mock_transit, mock_rise_set, auth_client
):
    """Quando há cruzamentos, o payload inclui rise/set no fuso local."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_get_body.return_value = (MagicMock(), "star")
    mock_ts.utc.return_value = MagicMock()
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel em falta")
    # 2026-01-15 08:05 e 16:40 UTC → Lisboa (UTC+0 no inverno) → "08:05"/"16:40".
    mock_rise_set.return_value = (
        datetime(2026, 1, 15, 8, 5, tzinfo=UTC),
        datetime(2026, 1, 15, 16, 40, tzinfo=UTC),
    )
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.0
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=1.5))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    resp = auth_client.post("/ephemeris/calculate", json={"target": "m42"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["rise"] == "08:05"
    assert data["set"] == "16:40"
    mock_rise_set.assert_called_once()


@patch("app.ephemeris.routes.find_rise_set", return_value=(None, None))
@patch("app.ephemeris.routes.find_transit", return_value=(None, None))
@patch("app.ephemeris.routes.planets")
@patch("app.ephemeris.routes.get_body_object")
@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.earth")
def test_ephemeris_calculate_sem_cruzamentos_omite_naser_por(
    mock_earth, mock_ts, mock_get_body, mock_planets, mock_transit, mock_rise_set, auth_client
):
    """Corpo circumpolar (sem cruzamentos): os campos rise/set são omitidos."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_get_body.return_value = (MagicMock(), "star")
    mock_ts.utc.return_value = MagicMock()
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel em falta")
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.0
    mock_ra = MagicMock()
    mock_ra.hours = 12.0
    mock_dec = MagicMock()
    mock_dec.degrees = 20.0
    mock_apparent.altaz.return_value = (mock_alt, mock_alt, MagicMock(au=1.5))
    mock_apparent.radec.return_value = (mock_ra, mock_dec, None)
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    resp = auth_client.post("/ephemeris/calculate", json={"target": "m42"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert "rise" not in data
    assert "set" not in data
