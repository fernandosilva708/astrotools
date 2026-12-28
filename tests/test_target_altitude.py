# SPDX-License-Identifier: GPL-2.0-only
"""Testes da altitude do alvo e masa de aire nos detalhes do diário e da galeria.

O módulo partilhado ``app.ephemeris.target`` materializa o alvo como ``Star``
fixa na direcção RA/Dec (graus decimais, a unidade guardada após o plate
solving) e avalia a qualidade óptica do instante registado: altitude e masa de
aire (Kasten & Young). Os testes seguem o padrão de degradação graciosa de
``tests/test_observation_moon.py`` (recursos Skyfield simulados + validação
numérica com o kernel DE440 real quando disponível).
"""

from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.ephemeris.airmass import airmass
from app.ephemeris.target import target_altitude_at
from app.models import GalleryImage, Observation, User
from app.timezone_utils import utc_now_naive

_DE440 = Path(__file__).resolve().parent.parent / "instance" / "ephem_data" / "de440.bsp"


@pytest.fixture(autouse=True)
def _sem_meteorologia_externa():
    """Evita pedidos de rede à API Archive nos testes de página deste módulo."""
    with patch("app.observations.routes.fetch_observation_weather", return_value=None):
        with patch("app.gallery.routes.fetch_observation_weather", return_value=None):
            yield


# -- módulo partilhado -----------------------------------------------------------


@patch("app.ephemeris.service.earth")
@patch("app.ephemeris.service.ts")
def test_target_altitude_at_devolve_posicao_e_masa(mock_ts, mock_earth):
    """Com recursos Skyfield simulados, devolve (altitude, masa de aire)."""
    mock_ts.utc.return_value = MagicMock()
    mock_observer = MagicMock()
    mock_earth.__add__.return_value = mock_observer
    mock_apparent = MagicMock()
    mock_alt = MagicMock()
    mock_alt.degrees = 45.8
    mock_apparent.altaz.return_value = (mock_alt, MagicMock(), MagicMock())
    mock_observer.at.return_value.observe.return_value.apparent.return_value = mock_apparent

    result = target_altitude_at(datetime(2026, 12, 28, 23, 30), 38.7169, -9.1395, 83.745, -5.391)
    assert result is not None
    altitude, am = result
    assert altitude == 45.8
    # A masa de aire é a função pura de Kasten & Young sobre a altitude.
    assert am == pytest.approx(airmass(45.8))


@patch("app.ephemeris.service.earth")
def test_target_altitude_at_sem_kernel_devolve_none(mock_earth):
    """Sem kernel DE440 (ou em falha), devolve None para degradação graciosa."""
    from app.ephemeris.service import EphemerisDataUnavailable

    mock_earth.__add__.side_effect = EphemerisDataUnavailable("kernel em falta")
    assert (
        target_altitude_at(datetime(2026, 12, 28, 23, 30), 38.7169, -9.1395, 83.745, -5.391) is None
    )


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_target_altitude_at_kernel_real_m42():
    """Validação numérica com o kernel real: M42 desde Lisboa em 28/12/2026.

    Instantâneo já validado contra a rota ``/ephemeris/calculate``: altitude
    45,8052° e masa de aire 1,39 — a convenção ``Star`` do módulo partilhado
    tem de coincidir com a do cálculo de efemérides.
    """
    result = target_altitude_at(datetime(2026, 12, 28, 23, 30), 38.7169, -9.1395, 83.745, -5.391)
    assert result is not None
    altitude, am = result
    assert altitude == pytest.approx(45.8052, abs=0.01)
    assert am == pytest.approx(1.39, abs=0.01)


# -- detalhes do diário ----------------------------------------------------------


def _make_obs(app, username: str, ra=None, dec=None):
    """Cria um utilizador e uma observação com coordenadas opcionais."""
    with app.app_context():
        user = User(username=username, email=f"{username}@example.com")
        user.set_password("pass123")
        db.session.add(user)
        db.session.flush()
        obs = Observation(
            target="M42",
            observed_at=utc_now_naive(),
            user_id=user.id,
            ra=ra,
            dec=dec,
        )
        db.session.add(obs)
        db.session.commit()
        return obs.id


@patch("app.observations.routes.target_altitude_at", return_value=(45.8, 1.39))
def test_details_page_shows_target_altitude_and_airmass(mock_target, client, app):
    """Com coordenadas e kernel, os detalhes mostram altitude e masa de aire."""
    obs_id = _make_obs(app, "tgt_ok", ra=83.745, dec=-5.391)
    client.post("/auth/login", data={"username": "tgt_ok", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'data-i18n="obs_detail_target_title"' in body
    assert 'data-i18n="obs_detail_target_altitude"' in body
    assert "45.8" in body
    assert "1.39" in body
    # Reutiliza a chave de masa de aire das efemérides (mesmo padrão).
    assert 'data-i18n="eph_airmass"' in body


@patch("app.observations.routes.target_altitude_at", return_value=(-2.0, None))
def test_details_page_alvo_abaixo_do_horizonte_omite_masa(mock_target, client, app):
    """Alvo abaixo do horizonte: mostra a altitude mas omite a masa de aire."""
    obs_id = _make_obs(app, "tgt_abaixo", ra=83.745, dec=-5.391)
    client.post("/auth/login", data={"username": "tgt_abaixo", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'data-i18n="obs_detail_target_altitude"' in body
    assert 'data-i18n="eph_airmass"' not in body


@patch("app.observations.routes.target_altitude_at", return_value=None)
def test_details_page_sem_kernel_omite_altitude_do_alvo(mock_target, client, app):
    """Sem kernel DE440 a secção do alvo fica de fora sem rebentar a página."""
    obs_id = _make_obs(app, "tgt_nokernel", ra=83.745, dec=-5.391)
    client.post("/auth/login", data={"username": "tgt_nokernel", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert 'data-i18n="obs_detail_target_title"' not in resp.data.decode("utf-8")


@patch("app.observations.routes.target_altitude_at")
def test_details_page_sem_coordenadas_omite_altitude(mock_target, client, app):
    """Sem RA/Dec guardados (resolve falhou) a secção é omitida sem cálculo."""
    obs_id = _make_obs(app, "tgt_semcoord")
    client.post("/auth/login", data={"username": "tgt_semcoord", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    assert 'data-i18n="obs_detail_target_title"' not in resp.data.decode("utf-8")
    mock_target.assert_not_called()


# -- detalhes da galeria ---------------------------------------------------------


def _make_image(app, username: str, ra=None, dec=None):
    """Cria um utilizador e uma imagem com data de captura e coordenadas."""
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
            captured_at=datetime(2026, 12, 28, 23, 30),
            ra=ra,
            dec=dec,
        )
        db.session.add(img)
        db.session.commit()
        return img.id


@patch("app.gallery.routes.target_altitude_at", return_value=(62.3, 1.13))
def test_gallery_details_show_target_altitude_and_airmass(mock_target, client, app):
    """Com coordenadas e kernel, os detalhes mostram altitude e masa de aire."""
    img_id = _make_image(app, "gtgt_ok", ra=83.745, dec=-5.391)
    client.post("/auth/login", data={"username": "gtgt_ok", "password": "pass123"})
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert 'data-i18n="obs_detail_target_title"' in body
    assert "62.3" in body
    assert "1.13" in body
    assert 'data-i18n="eph_airmass"' in body


@patch("app.gallery.routes.target_altitude_at", return_value=None)
def test_gallery_details_sem_kernel_omite_altitude_do_alvo(mock_target, client, app):
    """Sem kernel DE440 a secção do alvo fica de fora sem rebentar a página."""
    img_id = _make_image(app, "gtgt_nokernel", ra=83.745, dec=-5.391)
    client.post("/auth/login", data={"username": "gtgt_nokernel", "password": "pass123"})
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    assert 'data-i18n="obs_detail_target_title"' not in resp.data.decode("utf-8")


@patch("app.gallery.routes.target_altitude_at")
def test_gallery_details_sem_coordenadas_omite_altitude(mock_target, client, app):
    """Sem RA/Dec guardados (resolve falhou) a secção é omitida sem cálculo."""
    img_id = _make_image(app, "gtgt_semcoord")
    client.post("/auth/login", data={"username": "gtgt_semcoord", "password": "pass123"})
    resp = client.get(f"/gallery/details/{img_id}")
    assert resp.status_code == 200
    assert 'data-i18n="obs_detail_target_title"' not in resp.data.decode("utf-8")
    mock_target.assert_not_called()
