# SPDX-License-Identifier: GPL-2.0-only
"""Testes das passagens de satélites (ciclo 28).

Cobre o módulo partilhado ``app/ephemeris/passes.py`` (detecção de passagens
com curvas simuladas, limiar, limite de passagens, passagem em curso, falha),
a rota ``/ephemeris/passes`` e a regressão do ramo satélite de
``/ephemeris/calculate`` (vector topocêntrico sem ``.apparent()`` — o bug do
skyfield 1.55 que os mocks com ``MagicMock`` mascaravam).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.ephemeris.passes import find_passes
from app.models import User


@pytest.fixture
def auth_client(client, app):
    """Cliente autenticado para as rotas de efemérides."""
    with app.app_context():
        user = User(username="passes_user", email="passes@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()

    client.post("/auth/login", data={"username": "passes_user", "password": "password123"})
    return client


# ---------------------------------------------------------------------------
# Falsificadores do módulo passes (curvas de altitude triangulares)
# ---------------------------------------------------------------------------
class _FakeAngle:
    """Mimeta o objecto de ângulo do Skyfield (atributo ``degrees``)."""

    def __init__(self, degrees):
        self.degrees = degrees


class _FakeTimescale:
    """Timescale falso: reconstrói datetimes UTC aware a partir das listas."""

    def utc(self, years, months, days, hours, minutes):
        return [
            datetime(year, month, day, hour, minute, tzinfo=UTC)
            for year, month, day, hour, minute in zip(
                years, months, days, hours, minutes, strict=True
            )
        ]


class _FakePassObserver:
    """Observador topocêntrico falso com curva de altitude parametrizável.

    ``curve(minutes)`` devolve a altitude (graus) no minuto ``minutes`` após
    ``t0``. Suporta a avaliação vectorizada (lista de instantes, usada pela
    varredura) e escalar (datetime único, usada na refinação dos cruzamentos)
    — o mesmo contrato do vector ``satelite - topos`` do Skyfield, cujo
    ``.altaz(...)`` devolve o tuplo ``(alt, az, dist)``.
    """

    def __init__(self, t0: datetime, curve):
        self._t0 = t0
        self._curve = curve

    def at(self, t):
        obs = self
        scalar = not isinstance(t, list)
        moments = [t] if scalar else t

        class _Result:
            def altaz(self, temperature_C=None):
                alts = [obs._curve((moment - obs._t0).total_seconds() / 60.0) for moment in moments]
                # Escalar devolve Angle com float; vectoriado devolve série.
                alt_value = alts[0] if scalar else alts
                az_value = 0.0 if scalar else [0.0] * len(alts)
                return (_FakeAngle(alt_value), _FakeAngle(az_value), None)

        return _Result()


def _triangular_curve(passes):
    """Curva de altitude com passagens triangulares ``(pico, semi_largura, pico_alt)``.

    Fora de cada passagem a altitude é −90° (no espaço); dentro, decresce
    linearmente do pico até 0° nas bordas (semi_largura em minutos).
    """

    def curve(minutes: float) -> float:
        alt = -90.0
        for peak, half_width, peak_alt in passes:
            delta = abs(minutes - peak)
            if delta <= half_width:
                alt = max(alt, peak_alt * (1.0 - delta / half_width))
        return alt

    return curve


# ---------------------------------------------------------------------------
# find_passes
# ---------------------------------------------------------------------------
def test_find_passes_detecta_tres_passagens_com_refinacao():
    """Três passagens triangulares detectadas com início/fim refinados ao minuto."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    # Passagens: pico no minuto 100 (60°), 400 (30°) e 700 (80°), semi-largura 40.
    observer = _FakePassObserver(
        t0, _triangular_curve([(100, 40, 60.0), (400, 40, 30.0), (700, 40, 80.0)])
    )
    with patch("app.ephemeris.service.ts", _FakeTimescale()):
        passes = find_passes(observer, t0, hours=24, min_altitude_degrees=10.0)
    assert len(passes) == 3
    first = passes[0]
    # Limiar 10° numa triangular 60°/40 min: cruza aos minutos 100±40·(1−10/60)
    # ≈ 66,7 e 133,3. A amostra de 1 min detecta 67 (acima) e 134 (abaixo);
    # a refinação devolve 67 (nascer) e 133 (pôr, último minuto acima).
    assert first["start"] == t0 + timedelta(minutes=67)
    assert first["peak"] == t0 + timedelta(minutes=100)
    assert first["end"] == t0 + timedelta(minutes=133)
    assert first["max_altitude"] == pytest.approx(60.0)
    # Ordenação cronológica.
    assert passes[1]["peak"] > passes[0]["peak"]
    assert passes[2]["peak"] > passes[1]["peak"]


def test_find_passes_limite_max_passes():
    """O número de passagens é limitado por ``max_passes``."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    observer = _FakePassObserver(
        t0, _triangular_curve([(60, 30, 50.0), (160, 30, 50.0), (260, 30, 50.0)])
    )
    with patch("app.ephemeris.service.ts", _FakeTimescale()):
        passes = find_passes(observer, t0, hours=24, max_passes=2)
    assert len(passes) == 2


def test_find_passes_ignora_passagens_abaixo_do_limiar():
    """Passagens cujo pico fica abaixo do limiar não são reportadas."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    # Pico de 5°: nunca ultrapassa o limiar de 10°.
    observer = _FakePassObserver(t0, _triangular_curve([(100, 40, 5.0)]))
    with patch("app.ephemeris.service.ts", _FakeTimescale()):
        passes = find_passes(observer, t0, hours=24, min_altitude_degrees=10.0)
    assert passes == []


def test_find_passes_janela_limitada_a_hours():
    """Passagens para lá da janela ``hours`` não entram no resultado."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    # Pico no minuto 200, fora de uma janela de 2 horas.
    observer = _FakePassObserver(t0, _triangular_curve([(200, 40, 60.0)]))
    with patch("app.ephemeris.service.ts", _FakeTimescale()):
        passes = find_passes(observer, t0, hours=2)
    assert passes == []


def test_find_passes_passagem_em_curso_no_fim_da_janela():
    """Uma passagem ainda em curso no fim da janela é reportada até ao limite."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    # Passagem com pico no minuto 130 e semi-largura 40: ao minuto 170 (fim da
    # janela de 3 h) a altitude é 60·(1−40/40)·... ainda acima do limiar.
    observer = _FakePassObserver(t0, _triangular_curve([(130, 80, 60.0)]))
    with patch("app.ephemeris.service.ts", _FakeTimescale()):
        passes = find_passes(observer, t0, hours=3, min_altitude_degrees=10.0)
    assert len(passes) == 1
    # O fim é o último minuto da janela (a passagem não pôr dentro dela).
    assert passes[0]["end"] == t0 + timedelta(minutes=180)
    assert passes[0]["peak"] == t0 + timedelta(minutes=130)


def test_find_passes_falha_devolve_lista_vazia():
    """Se o observador rebenta, devolve ``[]`` para degradar graciosamente."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)

    class _FailingObserver:
        def at(self, t):
            raise RuntimeError("kernel em falha")

    with patch("app.ephemeris.service.ts", _FakeTimescale()):
        passes = find_passes(_FailingObserver(), t0, hours=24)
    assert passes == []


# ---------------------------------------------------------------------------
# Rota /ephemeris/passes
# ---------------------------------------------------------------------------
@patch("app.ephemeris.routes.find_passes")
@patch("app.ephemeris.routes.get_satellite")
def test_passes_route_success_formata_instantes_e_direccao(
    mock_get_satellite, mock_find_passes, auth_client
):
    """A rota formata instantes no fuso local, duração neutra e direcção cardeal."""
    satellite = MagicMock()
    satellite.name = "ISS (ZARYA)"
    mock_get_satellite.return_value = satellite
    # Lisboa em Dezembro é UTC+0: 22:00 UTC → 22:00 local.
    mock_find_passes.return_value = [
        {
            "start": datetime(2026, 12, 28, 22, 0, tzinfo=UTC),
            "peak": datetime(2026, 12, 28, 22, 3, tzinfo=UTC),
            "end": datetime(2026, 12, 28, 22, 6, tzinfo=UTC),
            "max_altitude": 62.0,
            "azimuth": 58.0,
        }
    ]
    resp = auth_client.post("/ephemeris/passes", json={"satellite": "ISS (ZARYA)"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "success"
    assert data["satellite"] == "ISS (ZARYA)"
    assert len(data["passes"]) == 1
    item = data["passes"][0]
    assert item["start"] == "28/12 22:00"
    assert item["end"] == "28/12 22:06"
    assert item["duration"] == "6m 00s"
    assert item["max_altitude"] == "62.0°"
    assert item["azimuth"] == "58°"
    # 58° fica a ±22,5° de NE (45°): direcção "Nordeste" (chave sat_dir_ne).
    assert item["az_key"] == "sat_dir_ne"
    mock_get_satellite.assert_called_once_with("ISS (ZARYA)")


@patch("app.ephemeris.routes.get_satellite", return_value=None)
def test_passes_route_satellite_inexistente(mock_get_satellite, auth_client):
    """Satélite desconhecido devolve 400 com error_key traduzível."""
    resp = auth_client.post("/ephemeris/passes", json={"satellite": "NAO-EXISTE"})
    assert resp.status_code == 400
    assert resp.get_json()["error_key"] == "eph_satellite_not_found"


@patch("app.ephemeris.routes.find_passes", return_value=[])
@patch("app.ephemeris.routes.get_satellite")
def test_passes_route_sem_passagens(mock_get_satellite, mock_find_passes, auth_client):
    """Sem passagens na janela a rota devolve lista vazia (o cliente avisa)."""
    satellite = MagicMock()
    satellite.name = "ISS (ZARYA)"
    mock_get_satellite.return_value = satellite
    resp = auth_client.post("/ephemeris/passes", json={"satellite": "ISS (ZARYA)"})
    assert resp.status_code == 200
    assert resp.get_json()["passes"] == []


@patch("app.ephemeris.routes.find_passes")
@patch("app.ephemeris.routes.get_satellite")
def test_passes_route_limita_janela_e_limiar(mock_get_satellite, mock_find_passes, auth_client):
    """Parâmetros ``hours``/``min_altitude`` são limitados a intervalos seguros."""
    satellite = MagicMock()
    satellite.name = "ISS (ZARYA)"
    mock_get_satellite.return_value = satellite
    mock_find_passes.return_value = []
    resp = auth_client.post(
        "/ephemeris/passes",
        json={"satellite": "ISS (ZARYA)", "hours": 999, "min_altitude": -50},
    )
    assert resp.status_code == 200
    kwargs = mock_find_passes.call_args.kwargs
    assert kwargs["hours"] == 48
    assert kwargs["min_altitude_degrees"] == 0.0


@patch("app.ephemeris.routes.get_satellite")
def test_passes_route_coordenadas_invalidas(mock_get_satellite, auth_client):
    """Latitude fora de intervalo devolve 400 (mensagem de validação em PT)."""
    satellite = MagicMock()
    satellite.name = "ISS (ZARYA)"
    mock_get_satellite.return_value = satellite
    resp = auth_client.post("/ephemeris/passes", json={"lat": 95.0})
    assert resp.status_code == 400
    assert "latitude" in resp.get_json()["message"]


def test_find_passes_varredura_vectorizada_uma_avaliacao():
    """24 h de passagens usam uma única avaliação vectorizada da janela."""
    t0 = datetime(2026, 6, 28, 0, 0, tzinfo=UTC)
    inner = _FakePassObserver(t0, _triangular_curve([(100, 40, 60.0)]))
    calls = {"vector": 0, "scalar": 0}

    class _CountingObserver:
        def at(self, t):
            if isinstance(t, list):
                calls["vector"] += 1
            else:
                calls["scalar"] += 1
            return inner.at(t)

    with patch("app.ephemeris.service.ts", _FakeTimescale()):
        find_passes(_CountingObserver(), t0, hours=24, min_altitude_degrees=10.0)
    assert calls["vector"] == 1
    assert calls["scalar"] == 0  # refinação por bissecção sobre a série já calculada


def test_passes_route_requires_login(client):
    """O endpoint de passagens exige autenticação."""
    resp = client.post("/ephemeris/passes", json={"satellite": "ISS (ZARYA)"})
    assert resp.status_code in (302, 401)


@patch("app.ephemeris.routes.find_passes", return_value=[])
@patch("app.ephemeris.routes.get_satellite")
def test_passes_route_usa_cache_entre_pedidos_iguais(
    mock_get_satellite, mock_find_passes, auth_client
):
    """Pedidos repetidos no mesmo bucket de 5 min não recalculam as passagens."""
    satellite = MagicMock()
    satellite.name = "ISS (ZARYA)"
    mock_get_satellite.return_value = satellite
    payload = {"satellite": "ISS (ZARYA)", "hours": 12, "min_altitude": 15}
    r1 = auth_client.post("/ephemeris/passes", json=payload)
    r2 = auth_client.post("/ephemeris/passes", json=payload)
    assert r1.status_code == r2.status_code == 200
    assert r1.get_json() == r2.get_json()
    assert mock_find_passes.call_count == 1


# ---------------------------------------------------------------------------
# Regressão: ramo satélite de /ephemeris/calculate (bug do .apparent())
# ---------------------------------------------------------------------------
class _FakeIcrf:
    """Mimeta o ICRF real do skyfield 1.55: tem ``altaz``/``radec``, NÃO ``apparent``."""

    def __init__(self, alt_deg=30.0, az_deg=211.0, dist_km=420.0, ra_hours=5.0, dec_deg=-10.0):
        self._alt = alt_deg
        self._az = az_deg
        self._dist = dist_km
        self._ra = ra_hours
        self._dec = dec_deg

    def altaz(self, temperature_C=None, pressure_mbar="standard"):
        return (_FakeAngle(self._alt), _FakeAngle(self._az), _FakeDist(self._dist))

    def radec(self):
        return (_FakeHours(self._ra), _FakeAngle(self._dec), None)


class _FakeDist:
    def __init__(self, km):
        self.km = km


class _FakeHours:
    def __init__(self, hours):
        self.hours = hours


class _FakeSatelliteBody:
    """Corpo satélite falso: ``body - topos`` devolve um ICRF (sem apparent)."""

    def __init__(self, icrf):
        self._icrf = icrf

    def __sub__(self, other):
        return self

    def at(self, t):
        return self._icrf


@patch("app.ephemeris.routes.ts")
@patch("app.ephemeris.routes.get_body_object")
def test_ephemeris_calculate_satelite_sem_apparent(mock_get_body, mock_ts, auth_client):
    """Regressão: o ramo satélite usa o vector topocêntrico directo (sem .apparent()).

    Com o skyfield 1.55 ``(satelite - topos).at(t)`` devolve um ICRF que não
    tem ``.apparent()`` — o código antigo rebentava com satélites reais (os
    testes anteriores mascaravam o bug por usarem MagicMock). Este teste usa um
    falsificador estrito que só expõe ``altaz``/``radec``.
    """
    mock_ts.utc.return_value = MagicMock()
    mock_get_body.return_value = (_FakeSatelliteBody(_FakeIcrf()), "satellite")
    resp = auth_client.post("/ephemeris/calculate", json={"target": "iss"})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["alt"] == "30.0000°"
    assert data["az"] == "211.0000°"
    assert data["distance"] == "420.00 km"
    # Satélites têm passos irregulares: sem linhas de culminação no payload.
    assert "transit_time" not in data
