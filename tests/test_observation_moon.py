# SPDX-License-Identifier: GPL-2.0-only
"""Testes do módulo lunar partilhado e da fase da Lua nos detalhes do diário."""

from datetime import datetime

from app import db
from app.ephemeris.moon import (
    NEW_MOON_EPOCH_JD,
    SYNODIC_MONTH_DAYS,
    moon_age_days,
    moon_illumination,
    moon_phase_at,
    moon_phase_key,
    moon_phase_name,
)
from app.ephemeris.service import get_ts
from app.models import Observation, User
from app.timezone_utils import utc_now_naive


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
