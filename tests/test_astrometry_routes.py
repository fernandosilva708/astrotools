# SPDX-License-Identifier: GPL-2.0-only
"""Testes das rotas do módulo de Plate Solving (``app/astrometry/routes.py``).

Cobrem o índice com filtro de estado e a submissão manual de imagens
(auto/offline/online), com as dependências externas (thread de solve, rede)
mockadas. O teste da chave da Astrometry.net vive em ``/config`` (com
``error_key`` traduzível); o endpoint duplicado ``/astrometry/test-key``
sem consumidor na UI foi removido.
"""

from unittest.mock import patch

import pytest

from app import db
from app.astrometry.services import AstrometrySettingsService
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
# Estados de plate solving traduzíveis (ciclo 20)
# ---------------------------------------------------------------------------
def test_plate_solve_status_key_maps_all_documented_statuses():
    """Todos os estados documentados no modelo têm chave i18n própria."""
    from app.astrometry.services import PLATE_SOLVE_STATUS_KEYS, plate_solve_status_key

    documented = [
        "INICIADA",
        "SUCESSO",
        "FALHOU",
        "TIMEOUT",
        "ASTAP_INDISPONIVEL",
        "SEM_INTERNET",
        "API_NAO_CONFIGURADA",
        "FALHA_AUTENTICACAO",
        "FALHA_SUBMISSAO",
        "FALHA_PROCESSAMENTO_REMOTO",
        "SOLUCAO_INVALIDA",
        "CANCELADA",
    ]
    for status in documented:
        assert status in PLATE_SOLVE_STATUS_KEYS
        assert plate_solve_status_key(status) == f"solve_status_{status.lower()}"
    # Estados desconhecidos ou ausentes caem na chave genérica.
    assert plate_solve_status_key("ESTADO_FUTURO") == "solve_status_desconhecido"
    assert plate_solve_status_key(None) == "solve_status_desconhecido"
    assert plate_solve_status_key("") == "solve_status_desconhecido"


def test_index_badges_carry_i18n_keys(app, client, owner, tmp_path):
    """Os badges do histórico trazem ``data-i18n`` com a chave do estado."""
    img = _image(owner, tmp_path, solved=True)
    db.session.add(
        PlateSolveAttempt(
            image_id=img.id,
            user_id=owner.id,
            image_path=img.filepath,
            filename=img.filename,
            method="ASTAP",
            attempt_order=1,
            status="FALHOU",
        )
    )
    db.session.commit()

    _login(client, "astro_owner")
    resp = client.get("/astrometry/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # Rótulo PT visível como fallback + chave de tradução no atributo.
    assert 'data-i18n="solve_status_falhou">FALHOU</mark>' in body


def test_index_status_filter_options_have_i18n(app, client, owner, tmp_path):
    """As opções do filtro de estado são traduzíveis nos 5 idiomas."""
    _login(client, "astro_owner")
    resp = client.get("/astrometry/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'data-i18n="solve_status_sucesso"' in body
    assert 'data-i18n="solve_status_astap_indisponivel"' in body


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


# -- resolução em lote de pendências (resolve_pending) ---------------------------


def test_resolve_pending_queues_own_images(app, client, owner, intruder, tmp_path):
    """O botão enfileira apenas as imagens pendentes do utilizador autenticado."""
    _image(owner, tmp_path, solved=False)
    _image(owner, tmp_path, solved=True)  # resolvida: fora do lote
    _image(intruder, tmp_path, solved=False)  # de outro utilizador

    _login(client, "astro_owner")
    with patch("app.astrometry.routes.schedule_auto_solve", return_value=1) as mock_sched:
        resp = client.post("/astrometry/resolve-pending", follow_redirects=True)
    assert resp.status_code == 200
    # Apenas a imagem pendente do próprio utilizador é enfileirada.
    args, _kwargs = mock_sched.call_args
    ids_arg = args[1]
    assert len(ids_arg) == 1
    assert "astrometry_resolve_pending_queued" in resp.data.decode("utf-8")


def test_resolve_pending_without_pending_images(app, client, owner, tmp_path):
    """Sem imagens pendentes a rota informa e não chama o solver."""
    _image(owner, tmp_path, solved=True)
    _login(client, "astro_owner")
    with patch("app.astrometry.routes.schedule_auto_solve") as mock_sched:
        resp = client.post("/astrometry/resolve-pending", follow_redirects=True)
    assert resp.status_code == 200
    mock_sched.assert_not_called()
    assert "astrometry_resolve_pending_none" in resp.data.decode("utf-8")


def test_resolve_pending_all_busy(app, client, owner, tmp_path):
    """Quando o solver não enfileira nenhuma (todas em curso), aviso 'busy'."""
    _image(owner, tmp_path, solved=False)
    _login(client, "astro_owner")
    with patch("app.astrometry.routes.schedule_auto_solve", return_value=0):
        resp = client.post("/astrometry/resolve-pending", follow_redirects=True)
    assert resp.status_code == 200
    assert "astrometry_resolve_pending_busy" in resp.data.decode("utf-8")


def test_resolve_pending_requires_login(client):
    """Sem sessão, a rota não existe (redirecciona para o início de sessão)."""
    resp = client.post("/astrometry/resolve-pending", follow_redirects=False)
    assert resp.status_code in (302, 401)


def test_index_shows_resolve_pending_button(app, client, owner, tmp_path):
    """O índice mostra o botão de lote apenas quando há imagens pendentes."""
    _image(owner, tmp_path, solved=False)
    _login(client, "astro_owner")
    resp = client.get("/astrometry/")
    body = resp.data.decode("utf-8")
    assert "astrometry.resolve_pending" in body or "/astrometry/resolve-pending" in body
    assert 'data-confirm-i18n="astrometry_resolve_pending_confirm"' in body
