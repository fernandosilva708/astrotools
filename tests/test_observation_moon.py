# SPDX-License-Identifier: GPL-2.0-only
"""Testes do módulo lunar partilhado e da fase da Lua nos detalhes do diário."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.ephemeris.moon import (
    NEW_MOON_EPOCH_JD,
    SYNODIC_MONTH_DAYS,
    moon_age_days,
    moon_altaz_at,
    moon_illumination,
    moon_phase_at,
    moon_phase_key,
    moon_phase_name,
    moon_rise_set_at,
    next_moon_phases,
)
from app.ephemeris.service import get_ts
from app.models import Observation, User
from app.timezone_utils import utc_now_naive


@pytest.fixture(autouse=True)
def _sem_meteorologia_externa():
    """Evita pedidos de rede à API Archive nos testes deste módulo.

    A secção meteorológica dos detalhes é testada em
    ``tests/test_observation_weather.py`` com a API simulada.
    """
    with patch("app.observations.routes.fetch_observation_weather", return_value=None):
        yield


def _jd_to_naive_utc(jd: float) -> datetime:
    """Converte JD TT num datetime UTC naive (para montar instantâneos de teste)."""
    return get_ts().tt_jd(jd).utc_datetime().replace(tzinfo=None)


def test_moon_age_at_new_moon_epoch():
    """No epoch de lua nova conhecido a idade é ~0 e a iluminação ~0%."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    assert moon_age_days(moment) < 0.01
    assert moon_illumination(0.0) == 0.0
    info = moon_phase_at(moment)
    assert info["phase_key"] == "moon_phase_new"
    assert info["phase_name"] == "Lua Nova"
    assert info["illumination"] == 0


def test_moon_full_at_half_synodic_month():
    """Meio mês sinódico depois da lua nova a Lua está cheia (~100%)."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD + SYNODIC_MONTH_DAYS / 2)
    info = moon_phase_at(moment)
    assert info["phase_key"] == "moon_phase_full"
    assert info["phase_name"] == "Lua Cheia"
    assert info["illumination"] == 100
    assert 14.0 < info["age_days"] < 15.5


def test_moon_age_wraps_after_synodic_month():
    """Após um mês sinódico a idade recomeça no ciclo (lua nova de novo)."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD + SYNODIC_MONTH_DAYS)
    assert moon_age_days(moment) < 0.05
    assert moon_phase_key(moon_age_days(moment)) == "moon_phase_new"


def test_moon_phase_name_key_consistency():
    """Nome PT e chave i18n provêm da mesma tabela (limites por idade)."""
    for age in (0.5, 3.0, 7.4, 11.0, 14.8, 18.0, 22.0, 26.0, 29.0):
        name = moon_phase_name(age)
        key = moon_phase_key(age)
        # Cada fase tem uma chave distinta e um nome não vazio.
        assert key.startswith("moon_phase_")
        assert name and name != "—"


def test_moon_illumination_monotonic_waxing():
    """Da lua nova à cheia a iluminação cresce monotonicamente."""
    previous = -1.0
    for age in (0.0, 3.7, 7.4, 11.1, 14.77):
        value = moon_illumination(age)
        assert value >= previous
        previous = value
    assert moon_illumination(14.77) > 0.99


def test_details_page_shows_moon_phase(client, app):
    """A página de detalhes mostra a fase da Lua quando há data de observação."""
    with app.app_context():
        user = User(username="moon_user", email="moon@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        # Instantâneo conhecido: lua nova do epoch → "Lua Nova" visível.
        moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
        obs = Observation(target="M31", observed_at=moment, user_id=user.id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
    client.post("/auth/login", data={"username": "moon_user", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert b"obs_detail_moon_title" in resp.data
    assert b"Lua Nova" in resp.data
    assert b"obs_moon_illum_label" in resp.data
    assert b"obs_moon_days_unit" in resp.data


def test_details_page_without_observed_at(client, app):
    """Sem data de observação a secção da Lua é omitida sem rebentar a página."""
    with app.app_context():
        user = User(username="moon_sem_data", email="moon2@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        obs = Observation(target="M42", observed_at=None, user_id=user.id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
    client.post("/auth/login", data={"username": "moon_sem_data", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert b"obs_detail_moon_title" not in resp.data


def test_details_page_with_recent_observation(client, app):
    """Observação recente (agora) também tem fase da Lua calculada."""
    with app.app_context():
        user = User(username="moon_actual", email="moon3@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        obs = Observation(target="Saturno", observed_at=utc_now_naive(), user_id=user.id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
    client.post("/auth/login", data={"username": "moon_actual", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert b"obs_detail_moon_title" in resp.data


# -- posição da Lua (altitude/azimute) nos detalhes do diário --------------------


@patch("app.ephemeris.service.planets")
@patch("app.ephemeris.service.ts")
@patch("app.ephemeris.service.earth")
def test_moon_altaz_at_devolve_posicao(mock_earth, mock_ts, mock_planets):
    """Com recursos Skyfield simulados, devolve (altitude, azimute) em graus."""
    mock_planets.__getitem__.return_value = MagicMock()  # planets["moon"]
    mock_ts.utc.return_value = MagicMock()
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 35.5
    mock_az = MagicMock()
    mock_az.degrees = 210.25
    mock_apparent.altaz.return_value = (mock_alt, mock_az, MagicMock())
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    result = moon_altaz_at(datetime(2026, 12, 27, 23, 0), 38.7223, -9.1393, 45.0)
    assert result == (35.5, 210.25)


@patch("app.ephemeris.service.planets")
def test_moon_altaz_at_sem_kernel_devolve_none(mock_planets):
    """Sem kernel DE440 (ou em falha), devolve None para degradação graciosa."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel em falta")
    assert moon_altaz_at(datetime(2026, 12, 27, 23, 0), 38.7223, -9.1393) is None


@patch("app.ephemeris.moon.moon_rise_set")
@patch("app.ephemeris.service.planets")
@patch("app.ephemeris.service.ts")
@patch("app.ephemeris.service.earth")
def test_moon_rise_set_at_delega_no_partilhado(mock_earth, mock_ts, mock_planets, mock_rs):
    """Com recursos simulados, delega em ``moon_rise_set`` na janela pedida."""
    mock_planets.__getitem__.return_value = MagicMock()  # planets["moon"]
    mock_ts.utc.return_value = MagicMock()
    mock_earth.__add__.return_value = MagicMock()
    rise, moon_set = MagicMock(), MagicMock()
    mock_rs.return_value = (rise, moon_set)

    got_rise, got_set = moon_rise_set_at(datetime(2026, 12, 27, 23, 0), 38.7223, -9.1393)
    assert got_rise is rise
    assert got_set is moon_set
    # Assinatura: moon_rise_set(moon, observer, t_start, t_end); a janela de
    # fim é a de início + 24 horas (timedelta aplicado ao Time simulado).
    args = mock_rs.call_args[0]
    assert args[2] is mock_ts.utc.return_value
    assert args[3] == args[2] + timedelta(hours=24)


@patch("app.ephemeris.service.planets")
def test_moon_rise_set_at_sem_kernel_devolve_nones(mock_planets):
    """Sem kernel DE440 (ou em falha), devolve ``(None, None)`` para degradar."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_planets.__getitem__.side_effect = EphemerisDataUnavailable("kernel em falta")
    assert moon_rise_set_at(datetime(2026, 12, 27, 23, 0), 38.7223, -9.1393) == (None, None)


@patch("app.observations.routes.moon_altaz_at", return_value=(35.5, 210.25))
def test_details_page_shows_moon_position(mock_altaz_at, client, app):
    """Com posição da Lua disponível, os detalhes mostram altitude/azimute."""
    with app.app_context():
        user = User(username="moon_pos", email="moon_pos@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        obs = Observation(target="M31", observed_at=utc_now_naive(), user_id=user.id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
    client.post("/auth/login", data={"username": "moon_pos", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert b"eph_moon_altitude" in resp.data
    assert b"35.5" in resp.data
    assert b"210.2" in resp.data
    # 35.5° > 0° → "Visível" (planner_visible).
    assert b"planner_visible" in resp.data


@patch("app.observations.routes.moon_altaz_at", return_value=(-12.0, 80.0))
def test_details_page_moon_below_horizon(mock_altaz_at, client, app):
    """Lua abaixo do horizonte: mostra 'Abaixo do Horizonte' (planner_hidden)."""
    with app.app_context():
        user = User(username="moon_neg", email="moon_neg@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        obs = Observation(target="M42", observed_at=utc_now_naive(), user_id=user.id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
    client.post("/auth/login", data={"username": "moon_neg", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert b"planner_hidden" in resp.data


@patch("app.observations.routes.moon_altaz_at", return_value=None)
def test_details_page_sem_kernel_omite_posicao_da_lua(mock_altaz_at, client, app):
    """Sem kernel DE440 a fase continua visível, mas a posição é omitida."""
    with app.app_context():
        user = User(username="moon_nokernel", email="moon_nokernel@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        obs = Observation(target="M45", observed_at=utc_now_naive(), user_id=user.id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
    client.post("/auth/login", data={"username": "moon_nokernel", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    # A fase (sem kernel) continua visível...
    assert b"obs_detail_moon_title" in resp.data
    # ...mas a linha de posição da Lua fica de fora.
    assert b"eph_moon_altitude" not in resp.data


@patch("app.observations.routes.moon_rise_set_at")
@patch("app.observations.routes.moon_altaz_at", return_value=(35.5, 210.25))
def test_details_page_shows_moon_rise_set(mock_altaz_at, mock_rise_set_at, client, app):
    """Com nascer/pôr disponíveis, os detalhes mostram as horas (fuso local)."""
    with app.app_context():
        user = User(username="moon_rs", email="moon_rs@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        obs = Observation(target="M31", observed_at=utc_now_naive(), user_id=user.id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
    # Instantes conhecidos (UTC): 14:05 e 02:30 — o formador converte para o
    # fuso da localização do utilizador (Europe/Lisbon por defeito).
    rise = datetime(2026, 12, 27, 14, 5)
    moon_set = datetime(2026, 12, 28, 2, 30)
    mock_rise_set_at.return_value = (rise, moon_set)
    client.post("/auth/login", data={"username": "moon_rs", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert b"dash_moon_rise" in resp.data
    assert b"dash_moon_set" in resp.data
    # 14:05 UTC → 14:05 em Lisboa (dezembro, sem hora de verão).
    assert b"14:05" in resp.data
    assert b"02:30" in resp.data


@patch("app.observations.routes.moon_rise_set_at", return_value=(None, None))
@patch("app.observations.routes.moon_altaz_at", return_value=(35.5, 210.25))
def test_details_page_sem_rise_set_omite_linha(mock_altaz_at, mock_rise_set_at, client, app):
    """Sem cruzamento na janela (ou sem kernel), a linha de nascer/pôr some."""
    with app.app_context():
        user = User(username="moon_nors", email="moon_nors@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        obs = Observation(target="M45", observed_at=utc_now_naive(), user_id=user.id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
    client.post("/auth/login", data={"username": "moon_nors", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    # A posição continua visível...
    assert b"eph_moon_altitude" in resp.data
    # ...mas a linha de nascer/pôr fica de fora.
    assert b"dash_moon_rise" not in resp.data


# -- calendário lunar (próximas fases principais) --------------------------------


def test_next_moon_phases_at_new_moon_epoch():
    """No epoch de lua nova a fase corrente (delta ≈ 0) vem primeiro."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    phases = next_moon_phases(moment)
    assert [p["phase_key"] for p in phases] == [
        "moon_phase_new",
        "moon_phase_first_quarter",
        "moon_phase_full",
        "moon_phase_last_quarter",
    ]
    deltas = [p["days_ahead"] for p in phases]
    assert deltas == sorted(deltas)
    # A lua nova está a acontecer agora; os quartos seguem a ordem sinódica.
    assert deltas[0] < 0.1
    # Quartos exactos do mês sinódico: ~7.4, ~14.8 e ~22.2 dias.
    assert 7.0 < deltas[1] < 7.8
    assert 14.4 < deltas[2] < 15.1
    assert 21.8 < deltas[3] < 22.5


def test_next_moon_phases_at_full_moon():
    """10 dias depois da lua nova: cheia é a próxima fase (~4.8 dias)."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD) + timedelta(days=10)
    phases = next_moon_phases(moment)
    assert [p["phase_key"] for p in phases] == [
        "moon_phase_full",
        "moon_phase_last_quarter",
        "moon_phase_new",
        "moon_phase_first_quarter",
    ]
    assert 4.4 < phases[0]["days_ahead"] < 5.2
    assert 11.8 < phases[1]["days_ahead"] < 12.6


def test_next_moon_phases_moments_naive_utc_e_coerentes():
    """Cada fase tem instante UTC naive coerente com ``days_ahead``."""
    moment = utc_now_naive()
    phases = next_moon_phases(moment)
    assert len(phases) == 4
    for p in phases:
        assert p["moment"].tzinfo is None
        assert 0.0 <= p["days_ahead"] <= SYNODIC_MONTH_DAYS
        assert p["phase_name"] and p["phase_key"]
        # O instante é o instantâneo dado deslocado em ``days_ahead`` dias
        # (tolerância do arredondamento a uma casa decimal: ±0.05 dias).
        expected = moment + timedelta(days=p["days_ahead"])
        assert abs((p["moment"] - expected).total_seconds()) < 0.06 * 86400


def test_next_moon_phases_limit():
    """``limit`` encurta a lista devolvida."""
    moment = utc_now_naive()
    assert len(next_moon_phases(moment, limit=2)) == 2
