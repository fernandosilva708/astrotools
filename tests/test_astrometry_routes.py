# SPDX-License-Identifier: GPL-2.0-only
"""Testes das rotas do módulo de Plate Solving (``app/astrometry/routes.py``).

Cobrem o índice com filtro de estado, a submissão manual de imagens
(auto/offline/online) e o teste da chave da Astrometry.net, com as
dependências externas (thread de solve, rede) mockadas.
"""

from unittest.mock import patch

import pytest

from app import db
from app.astrometry.services import AstrometrySettingsService, ConnectivityService
from app.models import GalleryImage, PlateSolveAttempt, User


@pytest.fixture
def owner(app):
    """Utilizador dono das imagens de teste."""
    user = User(username="astro_owner", email="astro_owner@example.com")
    user.set_password("Segredo123")
    user.astrometry_api_key = "chave-teste-123"
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def intruder(app):
    """Utilizador sem relações com as imagens (para testar 403)."""
    user = User(username="astro_intruder", email="astro_intruder@example.com")
    user.set_password("Segredo123")
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, username: str, password: str = "Segredo123"):
    return client.post(
        "/auth/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )


def _image(owner, tmp_path, *, solved=False, job_id=None, exists=True):
    """Cria uma imagem de teste; o ficheiro só existe se ``exists``."""
    path = tmp_path / "alvo.jpg"
    if exists:
        path.write_bytes(b"dummy")
    img = GalleryImage(
        filename="alvo.jpg",
        title="Alvo",
        filepath=str(path),
        user_id=owner.id,
        plate_solved=solved,
        astrometry_job_id=job_id,
    )
    db.session.add(img)
    db.session.commit()
    return img


# ---------------------------------------------------------------------------
# GET /astrometry/ — filtro por estado (linha 66)
# ---------------------------------------------------------------------------
def test_index_status_filter(app, client, owner, tmp_path):
    """O índice aplica o filtro ``status`` sobre o histórico de tentativas."""
    img = _image(owner, tmp_path, solved=True)
    db.session.add(
        PlateSolveAttempt(
            image_id=img.id,
            user_id=owner.id,
            image_path=img.filepath,
            filename=img.filename,
            method="ASTAP",
            attempt_order=1,
            status="SUCESSO",
        )
    )
    db.session.commit()

    _login(client, "astro_owner")
    resp = client.get("/astrometry/?status=SUCESSO")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Histórico de Tentativas" in body
    # O filtro está presente no formulário/estado devolvido ao template.
    assert "SUCESSO" in body


# ---------------------------------------------------------------------------
# POST /astrometry/submit/<id>
# ---------------------------------------------------------------------------
def test_submit_other_users_image_is_forbidden(app, client, owner, intruder, tmp_path):
    """Submeter a imagem de outro utilizador devolve 403."""
    img = _image(owner, tmp_path)
    _login(client, "astro_intruder")
    resp = client.post(f"/astrometry/submit/{img.id}")
    assert resp.status_code == 403


def test_submit_image_not_found_is_404(app, client, owner, tmp_path):
    """Um id de imagem inexistente devolve 404."""
    _login(client, "astro_owner")
    resp = client.post("/astrometry/submit/999999")
    assert resp.status_code == 404


def test_submit_already_in_progress(app, client, owner, tmp_path):
    """Imagem com ``astrometry_job_id`` não é re-submetida (aviso + redirect)."""
    img = _image(owner, tmp_path, job_id="job-123")
    _login(client, "astro_owner")
    resp = client.post(f"/astrometry/submit/{img.id}", follow_redirects=True)
    assert resp.status_code == 200
    assert "já se encontra em processo de resolução" in resp.get_data(as_text=True)


def test_submit_missing_file(app, client, owner, tmp_path):
    """Ficheiro ausente no sistema de ficheiros → aviso e redirect."""
    img = _image(owner, tmp_path, exists=False)
    _login(client, "astro_owner")
    resp = client.post(f"/astrometry/submit/{img.id}", follow_redirects=True)
    assert resp.status_code == 200
    assert "não encontrado no sistema de ficheiros" in resp.get_data(as_text=True)


def test_submit_online_without_key(app, client, owner, tmp_path):
    """Modo online sem chave configurada → aviso e redirect."""
    img = _image(owner, tmp_path)
    # Remove a chave do utilizador e garante que a app também não tem.
    owner.astrometry_api_key = None
    db.session.commit()
    with patch.object(AstrometrySettingsService, "is_configured", return_value=False):
        _login(client, "astro_owner")
        resp = client.post(f"/astrometry/submit/{img.id}?mode=online", follow_redirects=True)
    assert resp.status_code == 200
    assert "não está configurada" in resp.get_data(as_text=True)


@pytest.mark.parametrize(
    ("mode", "expected_flash"),
    [
        ("auto", "ASTAP com fallback automático"),
        ("online", "Astrometry.net iniciada em segundo plano"),
        ("offline", "Resolução local (ASTAP) iniciada"),
    ],
)
def test_submit_success_flashes_per_mode(app, client, owner, tmp_path, mode, expected_flash):
    """Cada modo devolve a mensagem de sucesso correcta quando o solve arranca."""
    img = _image(owner, tmp_path)
    _login(client, "astro_owner")
    with patch("app.astrometry.routes.start_solving_thread", return_value=True) as mock_start:
        resp = client.post(f"/astrometry/submit/{img.id}?mode={mode}", follow_redirects=True)
    assert resp.status_code == 200
    assert expected_flash in resp.get_data(as_text=True)
    # O modo validado é propagado à thread de solve.
    assert mock_start.call_args.kwargs["mode"] == mode


def test_submit_invalid_mode_falls_back_to_auto(app, client, owner, tmp_path):
    """Um modo inválido é normalizado para ``auto`` antes de arrancar o solve."""
    img = _image(owner, tmp_path)
    _login(client, "astro_owner")
    with patch("app.astrometry.routes.start_solving_thread", return_value=True) as mock_start:
        resp = client.post(f"/astrometry/submit/{img.id}?mode=xyz", follow_redirects=True)
    assert resp.status_code == 200
    assert "ASTAP com fallback automático" in resp.get_data(as_text=True)
    assert mock_start.call_args.kwargs["mode"] == "auto"


def test_submit_lock_busy_warning(app, client, owner, tmp_path):
    """Quando a thread não arranca (lock ocupado) é devolvido um aviso."""
    img = _image(owner, tmp_path)
    _login(client, "astro_owner")
    with patch("app.astrometry.routes.start_solving_thread", return_value=False):
        resp = client.post(f"/astrometry/submit/{img.id}", follow_redirects=True)
    assert resp.status_code == 200
    assert "já tem uma resolução em curso" in resp.get_data(as_text=True)


# ---------------------------------------------------------------------------
# POST /astrometry/test-key
# ---------------------------------------------------------------------------
def test_test_key_without_key_is_400(app, client, owner, tmp_path):
    """Sem chave no formulário nem configurada → 400."""
    # Utilizador sem chave e app sem ASTROMETRY_API_KEY.
    owner.astrometry_api_key = None
    db.session.commit()
    _login(client, "astro_owner")
    with patch.object(AstrometrySettingsService, "get_api_key", return_value=None):
        resp = client.post("/astrometry/test-key", data={})
    assert resp.status_code == 400
    assert resp.get_json()["success"] is False


def test_test_key_without_internet_is_503(app, client, owner, tmp_path):
    """Sem ligação à Internet → 503."""
    _login(client, "astro_owner")
    with patch.object(ConnectivityService, "check_internet", return_value=False):
        resp = client.post("/astrometry/test-key", data={"api_key": "chave-abc"})
    assert resp.status_code == 503
    assert resp.get_json()["success"] is False


def test_test_key_valid(app, client, owner, tmp_path):
    """Chave válida → JSON de sucesso com a mensagem do serviço."""
    _login(client, "astro_owner")
    with (
        patch.object(ConnectivityService, "check_internet", return_value=True),
        patch.object(
            AstrometrySettingsService, "test_connection", return_value=(True, "Autenticação OK")
        ),
    ):
        resp = client.post("/astrometry/test-key", data={"api_key": "chave-abc"})
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["success"] is True
    assert "Autenticação OK" in payload["message"]


def test_test_key_uses_form_key_over_stored(app, client, owner, tmp_path):
    """A chave do formulário tem prioridade sobre a chave armazenada."""
    _login(client, "astro_owner")
    with (
        patch.object(ConnectivityService, "check_internet", return_value=True),
        patch.object(
            AstrometrySettingsService, "test_connection", return_value=(False, "inválida")
        ) as mock_test,
    ):
        resp = client.post("/astrometry/test-key", data={"api_key": "chave-do-form"})
    assert resp.status_code == 200
    # Confirma que foi a chave do formulário (e não a armazenada) a ser testada.
    assert mock_test.call_args.args[0] == "chave-do-form"
