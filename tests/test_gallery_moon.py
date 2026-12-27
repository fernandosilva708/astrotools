# SPDX-License-Identifier: GPL-2.0-only
"""Testes da fase da Lua no instante da captura nos detalhes da galeria.

A fase é calculada pelo módulo partilhado ``app.ephemeris.moon`` a partir do
metadado ``captured_at`` (DATE-OBS do FITS, UTC naive); os testes montam
instantâneos conhecidos a partir do epoch de lua nova, como em
``tests/test_observation_moon.py``.
"""

from unittest.mock import patch

import pytest

from app import db
from app.ephemeris.moon import NEW_MOON_EPOCH_JD, moon_phase_at
from app.ephemeris.service import get_ts
from app.models import GalleryImage, User


@pytest.fixture(autouse=True)
def _sem_meteorologia_externa():
    """Evita pedidos de rede à API Archive nos testes deste módulo.

    A secção meteorológica dos detalhes é testada em
    ``tests/test_observation_weather.py`` com a API simulada.
    """
    with patch("app.gallery.routes.fetch_observation_weather", return_value=None):
        yield


def _jd_to_naive_utc(jd: float):
    """Converte JD TT num datetime UTC naive (para montar instantâneos de teste)."""
    return get_ts().tt_jd(jd).utc_datetime().replace(tzinfo=None)


def _make_image(app, username: str, captured_at):
    """Cria um utilizador e uma imagem com o instantâneo de captura dado."""
    with app.app_context():
        user = User(username=username, email=f"{username}@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        img = GalleryImage(
            filename="captura.fits",
            title="Captura de teste",
            filepath="/tmp/captura.fits",
            user_id=user.id,
            captured_at=captured_at,
        )
        db.session.add(img)
        db.session.commit()
        return img.id


def test_gallery_details_shows_moon_phase(client, app):
    """Com data de captura, os detalhes mostram a fase da Lua (lua nova do epoch)."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    img_id = _make_image(app, "gal_moon", moment)
    client.post("/auth/login", data={"username": "gal_moon", "password": "pass123"})
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    # Reutiliza as chaves i18n dos detalhes do diário (mesmo padrão).
    assert 'data-i18n="obs_detail_moon_title"' in body
    assert 'data-i18n="moon_phase_new"' in body
    assert "Lua Nova" in body
    assert 'data-i18n="obs_moon_illum_label"' in body
    assert 'data-i18n="obs_moon_days_unit"' in body


def test_gallery_details_without_captured_at(client, app):
    """Sem data de captura a secção da Lua é omitida sem rebentar a página."""
    img_id = _make_image(app, "gal_sem_data", None)
    client.post("/auth/login", data={"username": "gal_sem_data", "password": "pass123"})
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    assert 'data-i18n="obs_detail_moon_title"' not in resp.data.decode("utf-8")


def test_gallery_details_moon_failure_not_fatal(client, app):
    """Falha no cálculo lunar não rebenta a página: a secção fica omitida."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    img_id = _make_image(app, "gal_falha", moment)
    client.post("/auth/login", data={"username": "gal_falha", "password": "pass123"})
    with patch("app.gallery.routes.moon_phase_at", side_effect=RuntimeError("falha simulada")):
        resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    assert 'data-i18n="obs_detail_moon_title"' not in resp.data.decode("utf-8")


def test_moon_phase_at_accepts_naive_utc():
    """O módulo partilhado aceita UTC naive (sem tzinfo) sem rebentar."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    assert moment.tzinfo is None
    info = moon_phase_at(moment)
    assert info["phase_key"] == "moon_phase_new"


# -- posição da Lua (altitude/azimute) nos detalhes da galeria -------------------


@patch("app.gallery.routes.moon_altaz_at", return_value=(35.5, 210.25))
def test_gallery_details_show_moon_position(mock_altaz_at, client, app):
    """Com posição da Lua disponível, os detalhes mostram altitude/azimute."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    img_id = _make_image(app, "gal_pos", moment)
    client.post("/auth/login", data={"username": "gal_pos", "password": "pass123"})
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    # Reutiliza as chaves i18n dos detalhes do diário (mesmo padrão).
    assert 'data-i18n="eph_moon_altitude"' in body
    assert "35.5" in body
    assert "210.2" in body
    # 35.5° > 0° → "Visível" (planner_visible).
    assert 'data-i18n="planner_visible"' in body


@patch("app.gallery.routes.moon_altaz_at", return_value=None)
def test_gallery_details_sem_kernel_omite_posicao_da_lua(mock_altaz_at, client, app):
    """Sem kernel DE440 a fase continua visível, mas a posição é omitida."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    img_id = _make_image(app, "gal_nokernel", moment)
    client.post("/auth/login", data={"username": "gal_nokernel", "password": "pass123"})
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'data-i18n="obs_detail_moon_title"' in body
    assert 'data-i18n="eph_moon_altitude"' not in body


@patch("app.gallery.routes.moon_rise_set_at")
@patch("app.gallery.routes.moon_altaz_at", return_value=(35.5, 210.25))
def test_gallery_details_show_moon_rise_set(mock_altaz_at, mock_rise_set_at, client, app):
    """Com nascer/pôr disponíveis, os detalhes mostram as horas (fuso local)."""
    from datetime import datetime

    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    img_id = _make_image(app, "gal_rs", moment)
    # Instantes conhecidos (UTC): 14:05 e 02:30 — o formador converte para o
    # fuso da localização do utilizador (Europe/Lisbon por defeito).
    mock_rise_set_at.return_value = (datetime(2026, 12, 27, 14, 5), datetime(2026, 12, 28, 2, 30))
    client.post("/auth/login", data={"username": "gal_rs", "password": "pass123"})
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    # Reutiliza as chaves do painel "Esta Noite" (mesmo padrão).
    assert 'data-i18n="dash_moon_rise"' in body
    assert 'data-i18n="dash_moon_set"' in body
    # Dezembro em Lisboa não tem hora de verão → horas UTC exibidas tal qual.
    assert "14:05" in body
    assert "02:30" in body


@patch("app.gallery.routes.moon_rise_set_at", return_value=(None, None))
@patch("app.gallery.routes.moon_altaz_at", return_value=(35.5, 210.25))
def test_gallery_details_sem_rise_set_omite_linha(mock_altaz_at, mock_rise_set_at, client, app):
    """Sem cruzamento na janela (ou sem kernel), a linha de nascer/pôr some."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    img_id = _make_image(app, "gal_nors", moment)
    client.post("/auth/login", data={"username": "gal_nors", "password": "pass123"})
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    # A posição continua visível...
    assert 'data-i18n="eph_moon_altitude"' in body
    # ...mas a linha de nascer/pôr fica de fora.
    assert 'data-i18n="dash_moon_rise"' not in body


# -- condições meteorológicas no instante da captura ------------------------------


def _fake_weather():
    """Simula a resposta de ``fetch_observation_weather`` (API Archive)."""
    return {"temperature": 4.8, "clouds": 20, "wind": 10.1, "humidity": 75}


def test_gallery_details_shows_observation_weather(client, app):
    """Com data de captura, os detalhes mostram as condições no momento da captura."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    img_id = _make_image(app, "gal_weather", moment)
    client.post("/auth/login", data={"username": "gal_weather", "password": "pass123"})
    # Sobrepõe a fixture autouse (que simula None) com dados simulados.
    with patch("app.gallery.routes.fetch_observation_weather", return_value=_fake_weather()):
        resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'data-i18n="gallery_detail_weather_title"' in body
    assert "4.8" in body
    assert 'data-i18n="weather_clouds"' in body
    assert 'data-i18n="weather_wind"' in body
    assert 'data-i18n="weather_humidity"' in body


def test_gallery_details_weather_sem_captura(client, app):
    """Sem data de captura a secção meteorológica é omitida (sem pedido à API)."""
    img_id = _make_image(app, "gal_weather_sem", None)
    client.post("/auth/login", data={"username": "gal_weather_sem", "password": "pass123"})
    with patch("app.gallery.routes.fetch_observation_weather") as mock_fetch:
        resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    assert "gallery_detail_weather_title" not in resp.data.decode("utf-8")
    mock_fetch.assert_not_called()


def test_gallery_details_weather_em_falha(client, app):
    """Falha da API não rebenta a página: secção omitida."""
    moment = _jd_to_naive_utc(NEW_MOON_EPOCH_JD)
    img_id = _make_image(app, "gal_weather_falha", moment)
    client.post("/auth/login", data={"username": "gal_weather_falha", "password": "pass123"})
    with patch("app.gallery.routes.fetch_observation_weather", side_effect=Exception("sem rede")):
        resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    assert "gallery_detail_weather_title" not in resp.data.decode("utf-8")
