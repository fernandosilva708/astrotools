# SPDX-License-Identifier: GPL-2.0-only
"""Testes da criação automática de observações a partir da galeria (R4-3).

Cobre ``app/observations/auto.py`` (criação, deduplicação por janela,
casos-limite) e o gancho no pipeline de solve automático
(``solve_pipeline_background``).
"""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.models import GalleryImage, Observation, User
from app.observations.auto import (
    ACTION_CREATED,
    ACTION_LINKED,
    ACTION_SKIPPED,
    ensure_observation_for_image,
    ensure_observations_for_images,
)


@pytest.fixture
def user(app):
    """Utilizador de teste para as imagens da galeria."""
    user = User(username="obs_user", email="obs@example.com")
    user.set_password("password123")
    db.session.add(user)
    db.session.commit()
    return user.id


def _make_image(user_id, **kwargs):
    """Cria uma imagem de teste na galeria com valores por omissão razoáveis.

    A fixture ``app`` mantém um contexto de aplicação ativo durante o teste,
    pelo que ``db.session`` pode ser usado diretamente.
    """
    image = GalleryImage(
        filename=kwargs.pop("filename", "Light_test.fits"),
        filepath=kwargs.pop("filepath", "/tmp/Light_test.fits"),
        user_id=user_id,
        target_name=kwargs.pop("target_name", "M 31"),
        captured_at=kwargs.pop("captured_at", datetime(2026, 12, 24, 22, 0, 0)),
        **kwargs,
    )
    db.session.add(image)
    db.session.commit()
    return image.id


# ---------------------------------------------------------------------------
# Criação básica
# ---------------------------------------------------------------------------
def test_creates_observation_from_metadata(app, user):
    """Uma imagem com alvo e data cria e liga uma observação nova."""
    image_id = _make_image(user)
    observation, action = ensure_observation_for_image(app, image_id)
    assert action == ACTION_CREATED
    assert observation is not None
    assert observation.target == "M 31"
    assert observation.observed_at == datetime(2026, 12, 24, 22, 0, 0)
    assert observation.user_id == user
    image = GalleryImage.query.get(image_id)
    assert image is not None
    assert image.observation_id == observation.id


def test_copies_ra_dec_only_when_plate_solved(app, user):
    """RA/DEC são copiados apenas quando a imagem está resolvida."""
    solved_id = _make_image(user, plate_solved=True, ra=10.68, dec=41.27)
    unsolved_id = _make_image(user, filename="b.fits", target_name="NGC 1499", ra=99.0, dec=88.0)
    obs_solved, _ = ensure_observation_for_image(app, solved_id)
    obs_unsolved, _ = ensure_observation_for_image(app, unsolved_id)
    assert obs_solved is not None and obs_unsolved is not None
    assert obs_solved.ra == 10.68 and obs_solved.dec == 41.27
    assert obs_unsolved.ra is None and obs_unsolved.dec is None


def test_falls_back_to_created_at_without_capture_time(app, user):
    """Sem ``captured_at`` usa ``created_at`` como data de observação."""
    image_id = _make_image(user, captured_at=None)
    observation, action = ensure_observation_for_image(app, image_id)
    assert action == ACTION_CREATED
    assert observation is not None
    assert observation.observed_at is not None


# ---------------------------------------------------------------------------
# Deduplicação por janela
# ---------------------------------------------------------------------------
def test_same_target_within_window_links_existing(app, user):
    """Imagem do mesmo alvo dentro da janela liga à observação existente."""
    first_id = _make_image(user)
    second_id = _make_image(
        user,
        filename="b.fits",
        captured_at=datetime(2026, 12, 24, 22, 0, 0) + timedelta(hours=4),
    )
    first_obs, _ = ensure_observation_for_image(app, first_id)
    second_obs, action = ensure_observation_for_image(app, second_id)
    assert action == ACTION_LINKED
    assert first_obs is not None and second_obs is not None
    assert second_obs.id == first_obs.id


def test_dedup_target_is_case_insensitive(app, user):
    """A deduplicação ignora maiúsculas/minúsculas no alvo."""
    first_id = _make_image(user, target_name="M 31")
    second_id = _make_image(user, filename="b.fits", target_name="m 31")
    ensure_observation_for_image(app, first_id)
    _, action = ensure_observation_for_image(app, second_id)
    assert action == ACTION_LINKED
    assert Observation.query.count() == 1


def test_same_target_outside_window_creates_new(app, user):
    """Fora da janela temporal cria uma observação distinta."""
    first_id = _make_image(user)
    far_id = _make_image(
        user,
        filename="b.fits",
        captured_at=datetime(2026, 12, 24, 22, 0, 0) + timedelta(hours=24),
    )
    ensure_observation_for_image(app, first_id)
    _, action = ensure_observation_for_image(app, far_id)
    assert action == ACTION_CREATED
    assert Observation.query.count() == 2


def test_different_target_creates_new(app, user):
    """Alvos diferentes nunca partilham observação."""
    first_id = _make_image(user, target_name="M 31")
    other_id = _make_image(user, filename="b.fits", target_name="NGC 1499")
    ensure_observation_for_image(app, first_id)
    _, action = ensure_observation_for_image(app, other_id)
    assert action == ACTION_CREATED


def test_dedup_window_is_configurable(app, user, monkeypatch):
    """A janela de deduplicação vem de AUTO_OBSERVATION_DEDUP_HOURS."""
    monkeypatch.setitem(app.config, "AUTO_OBSERVATION_DEDUP_HOURS", 1)
    first_id = _make_image(user)
    later_id = _make_image(
        user,
        filename="b.fits",
        captured_at=datetime(2026, 12, 24, 22, 0, 0) + timedelta(hours=3),
    )
    ensure_observation_for_image(app, first_id)
    _, action = ensure_observation_for_image(app, later_id)
    assert action == ACTION_CREATED


def test_nearest_observation_wins(app, user, monkeypatch):
    """Com dois candidatos na janela, escolhe o mais próximo no tempo.

    Janela de 10 h: a observação A (00:00) e a B (15:00) coexistem; uma
    imagem às 10:00 está dentro da janela de ambas (10 h e 5 h) e tem de
    ligar à mais próxima (B), não à primeira inserida (A).
    """
    monkeypatch.setitem(app.config, "AUTO_OBSERVATION_DEDUP_HOURS", 10)
    base = datetime(2026, 12, 24, 0, 0, 0)
    a_id = _make_image(user, captured_at=base)
    b_id = _make_image(user, filename="b.fits", captured_at=base + timedelta(hours=15))
    c_id = _make_image(user, filename="c.fits", captured_at=base + timedelta(hours=10))
    obs_a, _ = ensure_observation_for_image(app, a_id)
    obs_b, _ = ensure_observation_for_image(app, b_id)
    assert obs_a is not None and obs_b is not None
    assert obs_b.id != obs_a.id  # 15 h > janela de 10 h → observação distinta
    linked, action = ensure_observation_for_image(app, c_id)
    assert action == ACTION_LINKED
    assert linked is not None
    assert linked.id == obs_b.id  # 5 h até B < 10 h até A


# ---------------------------------------------------------------------------
# Casos-limite
# ---------------------------------------------------------------------------
def test_skips_image_without_target(app, user):
    """Imagem sem ``target_name`` não gera observação."""
    image_id = _make_image(user, target_name=None)
    observation, action = ensure_observation_for_image(app, image_id)
    assert action == ACTION_SKIPPED
    assert observation is None
    assert Observation.query.count() == 0


def test_skips_already_linked_image(app, user):
    """Imagem já ligada a uma observação é ignorada (idempotência)."""
    image_id = _make_image(user)
    ensure_observation_for_image(app, image_id)
    _, action = ensure_observation_for_image(app, image_id)
    assert action == ACTION_SKIPPED
    assert Observation.query.count() == 1


def test_skips_unknown_image(app, user):
    """ID inexistente devolve SKIP sem exceção."""
    _, action = ensure_observation_for_image(app, 999999)
    assert action == ACTION_SKIPPED


def test_batch_counts_actions(app, user):
    """``ensure_observations_for_images`` conta as acções por imagem."""
    a_id = _make_image(user)
    b_id = _make_image(user, filename="b.fits")  # mesmo alvo, dentro da janela
    c_id = _make_image(user, filename="c.fits", target_name=None)
    counts = ensure_observations_for_images(app, [a_id, b_id, c_id])
    assert counts[ACTION_CREATED] == 1
    assert counts[ACTION_LINKED] == 1
    assert counts[ACTION_SKIPPED] == 1


def test_commit_false_rolls_back(app, user):
    """``commit=False`` (dry-run) não grava alterações na base de dados."""
    image_id = _make_image(user)
    ensure_observation_for_image(app, image_id, commit=False)
    db.session.rollback()
    assert Observation.query.count() == 0
    image = GalleryImage.query.get(image_id)
    assert image is not None
    assert image.observation_id is None


# ---------------------------------------------------------------------------
# Gancho no pipeline de solve automático
# ---------------------------------------------------------------------------
def test_solve_pipeline_creates_observation(app, user):
    """O pipeline automático cria a observação após o solve (sucesso)."""
    image_id = _make_image(user)
    from app.astrometry.solver import solve_pipeline_background

    fake_result = MagicMock(success=True, message="Resolvido.")
    with patch(
        "app.astrometry.solver.PlateSolveService",
        return_value=MagicMock(solve_image=MagicMock(return_value=fake_result)),
    ):
        with patch("app.astrometry.solver.BackgroundJobService") as mock_jobs:
            solve_pipeline_background(app, image_id)
    assert Observation.query.count() == 1
    mock_jobs.finish.assert_called_once()


def test_solve_pipeline_creates_observation_even_on_failure(app, user):
    """Uma falha de solve ainda cria a observação (metadados bastam)."""
    image_id = _make_image(user)
    from app.astrometry.solver import solve_pipeline_background

    fake_result = MagicMock(success=False, message="Sem estrelas.")
    with patch(
        "app.astrometry.solver.PlateSolveService",
        return_value=MagicMock(solve_image=MagicMock(return_value=fake_result)),
    ):
        with patch("app.astrometry.solver.BackgroundJobService"):
            solve_pipeline_background(app, image_id)
    assert Observation.query.count() == 1


def test_solve_pipeline_respects_disabled_flag(app, user, monkeypatch):
    """Com AUTO_OBSERVATIONS=0 o pipeline não cria observações."""
    monkeypatch.setitem(app.config, "AUTO_OBSERVATIONS", False)
    image_id = _make_image(user)
    from app.astrometry.solver import solve_pipeline_background

    fake_result = MagicMock(success=True, message="Resolvido.")
    with patch(
        "app.astrometry.solver.PlateSolveService",
        return_value=MagicMock(solve_image=MagicMock(return_value=fake_result)),
    ):
        with patch("app.astrometry.solver.BackgroundJobService"):
            solve_pipeline_background(app, image_id)
    assert Observation.query.count() == 0


def test_dedup_window_valor_invalido_usa_predefinicao(app):
    """Um valor de configuração não numérico recorre à janela predefinida."""
    from types import SimpleNamespace

    from app.observations.auto import (
        DEFAULT_DEDUP_WINDOW_HOURS,
        _dedup_window_hours,
    )

    invalida = SimpleNamespace(config={"AUTO_OBSERVATION_DEDUP_HOURS": "banana"})
    assert _dedup_window_hours(invalida) == DEFAULT_DEDUP_WINDOW_HOURS
    nula = SimpleNamespace(config={"AUTO_OBSERVATION_DEDUP_HOURS": None})
    assert _dedup_window_hours(nula) == DEFAULT_DEDUP_WINDOW_HOURS
    # Valores negativos são limitados a 1 hora.
    negativa = SimpleNamespace(config={"AUTO_OBSERVATION_DEDUP_HOURS": -5})
    assert _dedup_window_hours(negativa) == 1


def test_sem_contexto_de_aplicacao_cria_contexto_proprio(app, user):
    """Sem contexto ativo, a função cria um contexto próprio e funciona."""
    image_id = _make_image(user)
    with patch("app.observations.auto.has_app_context", return_value=False):
        observation, action = ensure_observation_for_image(app, image_id)
    assert action == ACTION_CREATED
    assert observation is not None


def test_falha_interna_devolve_skipped(app, user):
    """Qualquer erro interno é engolido: devolve skipped e não propaga."""
    with patch(
        "app.observations.auto._ensure_observation",
        side_effect=RuntimeError("falha inesperada"),
    ):
        observation, action = ensure_observation_for_image(app, 999)
    assert observation is None
    assert action == ACTION_SKIPPED


def test_falha_com_rollback_que_falha_ainda_devolve_skipped(app, user):
    """Se nem o rollback funciona, a função continua a devolver skipped."""
    fake_db = MagicMock()
    fake_db.session.rollback.side_effect = RuntimeError("rollback falhou")
    with (
        patch("app.observations.auto._ensure_observation", side_effect=RuntimeError("falha")),
        patch("app.observations.auto.db", fake_db),
    ):
        observation, action = ensure_observation_for_image(app, 999)
    assert observation is None
    assert action == ACTION_SKIPPED
