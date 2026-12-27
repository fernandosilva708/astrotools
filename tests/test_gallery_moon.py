# SPDX-License-Identifier: GPL-2.0-only
"""Testes da fase da Lua no instante da captura nos detalhes da galeria.

A fase é calculada pelo módulo partilhado ``app.ephemeris.moon`` a partir do
metadado ``captured_at`` (DATE-OBS do FITS, UTC naive); os testes montam
instantâneos conhecidos a partir do epoch de lua nova, como em
``tests/test_observation_moon.py``.
"""

from unittest.mock import patch

from app import db
from app.ephemeris.moon import NEW_MOON_EPOCH_JD, moon_phase_at
from app.ephemeris.service import get_ts
from app.models import GalleryImage, User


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
