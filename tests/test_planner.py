# SPDX-License-Identifier: GPL-2.0-only
from datetime import UTC, datetime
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


@patch("app.utils.LocationService.get_current_location", return_value=None)
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_index_sem_localizacao_usa_fallback(
    mock_ts, mock_earth, mock_location, auth_client
):
    """Sem localização (None), o planeador recorre às coordenadas de Lisboa."""
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 20.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/")
    assert response.status_code == 200


def test_planner_index_usa_catalogo_da_bd(auth_client, app):
    """Com objetos na base de dados, o planeador usa-os em vez do catálogo estático."""
    from app.models import CelestialObject

    with app.app_context():
        db.session.add(CelestialObject(name="ObjetoBD1", ra=5.5, dec=12.0))
        db.session.add(CelestialObject(name="ObjetoBD2", ra=12.0, dec=-30.0))
        db.session.commit()

    with (
        patch("app.utils.LocationService.get_current_location") as mock_location,
        patch("app.planner.routes.earth") as mock_earth,
        patch("app.planner.routes.ts"),
    ):
        mock_loc = MagicMock()
        mock_loc.latitude = 40.0
        mock_loc.longitude = -8.0
        mock_loc.timezone = "Europe/Lisbon"
        mock_location.return_value = mock_loc
        mock_observer = MagicMock()
        mock_earth.__add__.return_value = mock_observer
        mock_altaz = MagicMock()
        mock_altaz.degrees = 55.0
        mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

        response = auth_client.get("/planner/")
        assert response.status_code == 200
        body = response.data.decode()
        assert "ObjetoBD1" in body
        assert "ObjetoBD2" in body


@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_registo_link_inclui_coordenadas_em_graus(
    mock_ts, mock_earth, mock_location, auth_client, app
):
    """O botão "Registar" leva RA/Dec em graus decimais (RA do catálogo em horas × 15)."""
    from app.models import CelestialObject

    with app.app_context():
        # ra=1.0 h -> 15.0°; dec=45.0° (valores distintos para não ambiguarizar).
        db.session.add(CelestialObject(name="CoordTeste", ra=1.0, dec=45.0))
        db.session.commit()

    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    mock_location.return_value = mock_loc
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 55.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/")
    assert response.status_code == 200
    body = response.data.decode()
    # O link para o diário traz as coordenadas já convertidas para graus.
    assert "observations/add" in body
    assert "ra=15.0000" in body
    assert "dec=45.0000" in body


@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.ts")
def test_planner_index_efemerides_indisponiveis(mock_ts, mock_location, auth_client):
    """Se os efemérides estiverem indisponíveis, a lista de objetos fica vazia."""
    # Importada do módulo sob teste (a referência ligada no import): garante
    # que a exceção lançada é a mesma que o ``except`` da rota apanha.
    from app.planner.routes import EphemerisDataUnavailable

    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    mock_location.return_value = mock_loc
    mock_ts.utc.side_effect = EphemerisDataUnavailable("kernel DE440 indisponível")

    response = auth_client.get("/planner/")
    assert response.status_code == 200
    # Nenhum objeto é listado quando o cálculo falha.
    assert "Polaris" not in response.data.decode()


@patch("app.utils.LocationService.get_current_location", return_value=None)
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_sem_localizacao_usa_fallback(
    mock_ts, mock_earth, mock_location, auth_client
):
    """O gráfico de altitude também tolera ausência de localização."""
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 15.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/chart/Polaris")
    assert response.status_code == 200
    data = response.get_json()
    assert data is not None
    assert len(data["labels"]) == 13


def test_planner_chart_objeto_da_bd(auth_client, app):
    """Um objeto guardado na base de dados é resolvido pelo nome (ilike)."""
    from app.models import CelestialObject

    with app.app_context():
        db.session.add(CelestialObject(name="Nebulosa Teste", ra=5.5, dec=12.0))
        db.session.commit()

    with (
        patch("app.utils.LocationService.get_current_location") as mock_location,
        patch("app.planner.routes.earth") as mock_earth,
        patch("app.planner.routes.ts"),
    ):
        mock_loc = MagicMock()
        mock_loc.latitude = 40.0
        mock_loc.longitude = -8.0
        mock_loc.timezone = "Europe/Lisbon"
        mock_location.return_value = mock_loc
        mock_observer = MagicMock()
        mock_earth.__add__.return_value = mock_observer
        mock_altaz = MagicMock()
        mock_altaz.degrees = 42.0
        mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

        response = auth_client.get("/planner/chart/nebulosa teste")
        assert response.status_code == 200
        data = response.get_json()
        assert data is not None
        assert data["object"] == "nebulosa teste"
        assert data["altitudes"][0] == 42.0


def test_planner_chart_objeto_inexistente_devolve_404(auth_client):
    """Um objeto desconhecido devolve 404 JSON sem calcular efemérides."""
    response = auth_client.get("/planner/chart/objeto-que-nao-existe-xyz")
    assert response.status_code == 404
    data = response.get_json()
    assert data is not None
    assert data["error"] == "Objeto não encontrado"


@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.ts")
def test_planner_chart_efemerides_indisponiveis_devolve_503(mock_ts, mock_location, auth_client):
    """Kernel indisponível no gráfico devolve 503 com a mensagem de erro."""
    # Importada do módulo sob teste (ver comentário no teste anterior).
    from app.planner.routes import EphemerisDataUnavailable

    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    mock_location.return_value = mock_loc
    mock_ts.utc.side_effect = EphemerisDataUnavailable("kernel DE440 indisponível")

    response = auth_client.get("/planner/chart/Polaris")
    assert response.status_code == 503
    data = response.get_json()
    assert data is not None
    assert "indisponível" in data["error"]


@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_com_pesquisa_data_hora(mock_ts, mock_earth, mock_location, auth_client):
    """O gráfico começa no instante pesquisado (coerente com a lista do índice)."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 30.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/chart/Polaris?data=2026-12-24&hora=23:00")
    assert response.status_code == 200
    # A primeira chamada de ts.utc é o instante pesquisado (convertido para
    # UTC no fuso local; em dezembro Lisboa é UTC+0, logo 23:00).
    first_call = mock_ts.utc.call_args_list[0][0]
    assert first_call[:5] == (2026, 12, 24, 23, 0)


@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_pesquisa_invalida_recorre_a_agora(
    mock_ts, mock_earth, mock_location, auth_client
):
    """Data/hora inválida no gráfico não rebenta: a janela começa em "agora"."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_loc.timezone = "Europe/Lisbon"
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 30.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/chart/Polaris?data=banana&hora=99:99")
    assert response.status_code == 200
    data = response.get_json()
    assert data is not None
    assert len(data["labels"]) == 13
    # Sem instante válido, a janela começa em "agora" (ano/mês atuais, não
    # na pesquisa inválida — que nem sequer tem data parseável).
    now_utc = datetime.now(UTC)
    first_call = mock_ts.utc.call_args_list[0][0]
    assert (first_call[0], first_call[1]) == (now_utc.year, now_utc.month)


# -- série da Lua no gráfico de altitude -----------------------------------------


@patch("app.planner.routes.moon_altaz")
@patch("app.planner.routes.planets")
@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_inclui_serie_da_lua(
    mock_ts, mock_earth, mock_location, mock_planets, mock_moon_altaz, auth_client
):
    """Com efemérides da Lua, o gráfico inclui ``moon_altitudes`` (13 pontos)."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 30.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    mock_planets.__getitem__.return_value = object()  # corpo "moon" qualquer
    # Altitudes da Lua: primeira acima do horizonte, depois abaixo (clamp 0°).
    mock_moon_altaz.side_effect = [(15.0, 100.0), (-5.0, 110.0)] + [(20.0, 120.0)] * 11

    response = auth_client.get("/planner/chart/Polaris")
    assert response.status_code == 200
    data = response.get_json()
    assert len(data["moon_altitudes"]) == 13
    assert data["moon_altitudes"][0] == 15.0
    # Abaixo do horizonte fica em 0° (mesmo clamp da série do alvo).
    assert data["moon_altitudes"][1] == 0.0


@patch("app.planner.routes.planets")
@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_sem_serie_da_lua_sem_kernel(
    mock_ts, mock_earth, mock_location, mock_planets, auth_client
):
    """Sem kernel DE440 o gráfico é devolvido só com a série do alvo."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 30.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("sem kernel")

    response = auth_client.get("/planner/chart/Polaris")
    assert response.status_code == 200
    data = response.get_json()
    assert len(data["altitudes"]) == 13
    assert "moon_altitudes" not in data


@patch("app.planner.routes.moon_altaz", side_effect=RuntimeError("falha simulada"))
@patch("app.planner.routes.planets")
@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_serie_da_lua_omitida_em_falha(
    mock_ts, mock_earth, mock_location, mock_planets, mock_moon_altaz, auth_client
):
    """Falha no cálculo da Lua não rebenta o gráfico: série omitida."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 30.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    mock_planets.__getitem__.return_value = object()

    response = auth_client.get("/planner/chart/Polaris")
    assert response.status_code == 200
    data = response.get_json()
    assert len(data["altitudes"]) == 13
    assert "moon_altitudes" not in data


@patch("app.planner.routes.catalog_transits")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
@patch("app.utils.LocationService.get_current_location")
def test_planner_index_inclui_culminacao_dos_visiveis(
    mock_location, mock_ts, mock_earth, mock_catalog_transits, auth_client
):
    """Objetos visíveis ganham a linha de culminação (melhor instante)."""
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

    # 2026-12-27 23:47 UTC → Lisboa (UTC+0 no inverno) → "23:47".
    mock_catalog_transits.return_value = [datetime(2026, 12, 27, 23, 47, tzinfo=UTC)]

    response = auth_client.get("/planner/")
    assert response.status_code == 200
    body = response.data.decode()
    assert "Culminação" in body
    assert "23:47" in body
    # Amostragem grosseira para caber no orçamento do Raspberry Pi.
    assert mock_catalog_transits.call_args.kwargs["coarse_step_minutes"] == 30
    assert mock_catalog_transits.call_args.kwargs["fine_step_minutes"] == 5


@patch("app.planner.routes.catalog_transits", return_value=None)
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
@patch("app.utils.LocationService.get_current_location")
def test_planner_index_sem_culminacao_omite_campo(
    mock_location, mock_ts, mock_earth, mock_catalog_transits, auth_client
):
    """Em falha de cálculo (None, None) a linha de culminação é omitida."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 45.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/")
    assert response.status_code == 200
    body = response.data.decode()
    assert "Culminação" not in body


@patch("app.planner.routes.catalog_transits")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
@patch("app.utils.LocationService.get_current_location")
def test_planner_index_objeto_nao_visivel_nao_calcula_culminacao(
    mock_location, mock_ts, mock_earth, mock_catalog_transits, auth_client
):
    """Objetos abaixo do horizonte não gastam cálculo de culminação."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = -5.0  # abaixo do horizonte → invisível
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    response = auth_client.get("/planner/")
    assert response.status_code == 200
    mock_catalog_transits.assert_not_called()


@patch("app.planner.routes.planets")
@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_inclui_serie_masa_de_aire(
    mock_ts, mock_earth, mock_location, mock_planets, auth_client
):
    """O gráfico inclui ``airmasses`` (13 pontos) derivada da altitude."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 30.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    # Sem kernel: só alvo + masa de aire (sem série da Lua).
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("sem kernel")

    response = auth_client.get("/planner/chart/Polaris")
    assert response.status_code == 200
    data = response.get_json()
    assert len(data["airmasses"]) == 13
    # Kasten-Young a 30°: ≈ 1.99 (mesma fórmula testada em test_ephemeris_airmass).
    assert data["airmasses"][0] == pytest.approx(1.99, abs=0.01)


@patch("app.planner.routes.planets")
@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_masa_de_aire_nula_abaixo_do_horizonte(
    mock_ts, mock_earth, mock_location, mock_planets, auth_client
):
    """Abaxo do horizonte a masa de aire é ``None`` (JSON null), sem valor inventado."""
    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc

    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = -5.0  # abaixo do horizonte
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)

    from app.ephemeris.service import EphemerisDataUnavailable

    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("sem kernel")

    response = auth_client.get("/planner/chart/Polaris")
    assert response.status_code == 200
    data = response.get_json()
    # A série de altitude mantém o clamp a 0°, mas a masa de aire é null.
    assert data["altitudes"] == [0.0] * 13
    assert data["airmasses"] == [None] * 13


@patch("app.planner.routes.planets")
@patch("app.utils.LocationService.get_current_location")
@patch("app.planner.routes.earth")
@patch("app.planner.routes.ts")
def test_planner_chart_usa_cache_entre_pedidos_iguais(
    mock_ts, mock_earth, mock_location, mock_planets, auth_client
):
    """Pedidos repetidos no mesmo bucket não recalculam as 13 avaliações."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_loc = MagicMock()
    mock_loc.latitude = 40.0
    mock_loc.longitude = -8.0
    mock_location.return_value = mock_loc
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_altaz = MagicMock()
    mock_altaz.degrees = 30.0
    mock_observer.at().observe().apparent().altaz.return_value = (mock_altaz, mock_altaz, None)
    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("sem kernel")

    r1 = auth_client.get("/planner/chart/Polaris")
    calls = mock_ts.utc.call_count
    r2 = auth_client.get("/planner/chart/Polaris")
    assert r1.get_json() == r2.get_json()
    assert mock_ts.utc.call_count == calls
