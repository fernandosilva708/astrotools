# SPDX-License-Identifier: GPL-2.0-only
"""Testes do módulo de coordenação de plate solving (``app/astrometry/solver.py``)."""

from unittest.mock import MagicMock, patch

from app import db
from app.astrometry import solver as solver_module
from app.astrometry.solver import (
    extract_coords_from_wcs,
    solve_image_sync,
    solve_pipeline_background,
    start_solving_thread,
)
from app.models import GalleryImage, User


def test_extract_coords_from_wcs_valid_file(tmp_path):
    wcs_content = b"""SIMPLE  =                    T / file does conform to FITS standard
BITPIX  =                  -64 / number of bits per data pixel
NAXIS   =                    2 / number of data axes
CRVAL1  =           13.5015690 / [deg] Coordinate value at reference point
CRVAL2  =            8.5020110 / [deg] Coordinate value at reference point
CTYPE1  = 'RA---TAN'           / TAN (gnomonic) projection
CTYPE2  = 'DEC--TAN'           / TAN (gnomonic) projection
END
"""
    # Pad out lines to 80 characters to simulate a real FITS header
    cards = wcs_content.split(b"\n")
    padded_content = b"".join([c.ljust(80, b" ") for c in cards])

    file_path = tmp_path / "dummy.wcs"
    file_path.write_bytes(padded_content)

    ra, dec = extract_coords_from_wcs(str(file_path))

    assert ra is not None
    assert dec is not None
    assert round(ra, 4) == 13.5016
    assert round(dec, 4) == 8.5020


def test_extract_coords_from_wcs_missing_keys(tmp_path):
    wcs_content = b"""SIMPLE  =                    T / file does conform to FITS standard
END
"""
    cards = wcs_content.split(b"\n")
    padded_content = b"".join([c.ljust(80, b" ") for c in cards])

    file_path = tmp_path / "dummy_missing.wcs"
    file_path.write_bytes(padded_content)

    ra, dec = extract_coords_from_wcs(str(file_path))

    assert ra is None
    assert dec is None


def test_extract_coords_from_wcs_file_not_found():
    with patch("builtins.open", side_effect=FileNotFoundError):
        ra, dec = extract_coords_from_wcs("non_existent.wcs")

    assert ra is None
    assert dec is None


# ---------------------------------------------------------------------------
# Auxiliares
# ---------------------------------------------------------------------------
def _make_image(tmp_path, name="alvo.fits", user_name="solve_user"):
    """Cria utilizador e imagem com ficheiro real; devolve ``(user, image)``."""
    ficheiro = tmp_path / name
    ficheiro.write_bytes(b"FITSDUMMY")
    user = User(username=user_name, email=f"{user_name}@example.com")
    user.set_password("password123")
    db.session.add(user)
    db.session.flush()
    image = GalleryImage(filename=name, filepath=str(ficheiro), user_id=user.id)
    db.session.add(image)
    db.session.commit()
    return user, image


def _mock_service(result):
    """Substitui ``PlateSolveService`` por um mock com ``solve_image`` controlado."""
    return patch.object(
        solver_module,
        "PlateSolveService",
        return_value=MagicMock(solve_image=MagicMock(return_value=result)),
    )


_OK = MagicMock(success=True, message="Resolvido.")


# ---------------------------------------------------------------------------
# solve_image_sync
# ---------------------------------------------------------------------------
def test_solve_image_sync_success(app, tmp_path):
    """Solve síncrona delega no serviço e propaga o resultado."""
    _, image = _make_image(tmp_path)
    with _mock_service(_OK) as mock_cls:
        res = solve_image_sync(app, image.id)
    assert res.success is True
    kwargs = mock_cls.return_value.solve_image.call_args.kwargs
    assert kwargs["image_id"] == image.id
    assert kwargs["user_id"] == image.user_id


def test_solve_image_sync_missing_image(app):
    """ID inexistente devolve FALHOU sem tocar no serviço."""
    res = solve_image_sync(app, 999999)
    assert res.success is False
    assert res.method == "NONE"
    assert "não encontrado" in res.message


# ---------------------------------------------------------------------------
# solve_pipeline_background
# ---------------------------------------------------------------------------
def test_solve_pipeline_missing_image_finishes_failed(app):
    """Imagem desaparecida marca o job como falhado sem executar o solve."""
    with patch.object(solver_module, "BackgroundJobService") as mock_jobs:
        solve_pipeline_background(app, 999999)
    mock_jobs.finish.assert_called_once()
    kwargs = mock_jobs.finish.call_args.kwargs
    assert kwargs["status"] == "failed"
    assert kwargs["record_last_run"] is False


def test_solve_pipeline_rolls_back_when_commit_fails(app, tmp_path):
    """Falha no commit do ``finally`` aciona rollback sem propagar exceção."""
    _, image = _make_image(tmp_path)
    image.astrometry_job_id = "job-x"
    db.session.commit()

    with (
        _mock_service(_OK),
        patch.object(solver_module, "BackgroundJobService"),
        patch.object(db.session, "commit", side_effect=RuntimeError("BD indisponível")),
        patch.object(db.session, "rollback") as mock_rollback,
        patch.object(solver_module, "ensure_observation_for_image", return_value=(None, "skipped")),
    ):
        solve_pipeline_background(app, image.id)
    mock_rollback.assert_called_once()


def test_solve_pipeline_auto_observation_exception_is_contained(app, tmp_path):
    """Exceção na criação automática do diário não interfere com o job."""
    _, image = _make_image(tmp_path)
    with (
        _mock_service(_OK),
        patch.object(solver_module, "BackgroundJobService") as mock_jobs,
        patch.object(
            solver_module,
            "ensure_observation_for_image",
            side_effect=RuntimeError("falha no diário"),
        ),
    ):
        solve_pipeline_background(app, image.id)
    mock_jobs.finish.assert_called_once()
    assert mock_jobs.finish.call_args.kwargs["status"] == "completed"


def test_solve_pipeline_unexpected_exception_marks_failed(app, tmp_path):
    """Excepção inesperada no solve é contida e marca o job como falhado.

    Teste determinístico do ramo ``except`` do pipeline (antes coberto apenas
    por corrida de threads nos testes de upload, o que tornava a cobertura
    não determinística).
    """
    _, image = _make_image(tmp_path)
    with (
        patch.object(solver_module, "PlateSolveService", side_effect=RuntimeError("boom")),
        patch.object(solver_module, "BackgroundJobService") as mock_jobs,
    ):
        solve_pipeline_background(app, image.id)
    mock_jobs.finish.assert_called_once()
    kwargs = mock_jobs.finish.call_args.kwargs
    assert kwargs["status"] == "failed"
    assert kwargs["last_result"] == "Erro inesperado: RuntimeError"


# ---------------------------------------------------------------------------
# _max_solve_workers
# ---------------------------------------------------------------------------
def test_max_solve_workers_variants(app):
    """Valor inválido recua para 2; mínimo absoluto é 1."""
    app.config["AUTO_SOLVE_MAX_WORKERS"] = "abc"
    assert solver_module._max_solve_workers(app) == 2
    app.config["AUTO_SOLVE_MAX_WORKERS"] = 0
    assert solver_module._max_solve_workers(app) == 1
    app.config["AUTO_SOLVE_MAX_WORKERS"] = 5
    assert solver_module._max_solve_workers(app) == 5


# ---------------------------------------------------------------------------
# schedule_auto_solve
# ---------------------------------------------------------------------------
def test_schedule_auto_solve_survives_acquire_exception(app, tmp_path):
    """Exceções ao adquirir o lock são registadas e não interrompem a fila."""
    _, image = _make_image(tmp_path)
    with patch.object(
        solver_module, "_try_acquire_solve", side_effect=RuntimeError("lock rebentou")
    ):
        assert solver_module.schedule_auto_solve(app, [image.id]) == 0


# ---------------------------------------------------------------------------
# start_solving_thread
# ---------------------------------------------------------------------------
class _FakeThread:
    """Thread simulada que regista os argumentos sem executar nada."""

    instances: list = []

    def __init__(self, target=None, args=(), daemon=None):
        self.target = target
        self.args = args
        self.daemon = daemon
        _FakeThread.instances.append(self)

    def start(self):
        pass


def _patch_thread():
    _FakeThread.instances = []
    return patch.object(solver_module.threading, "Thread", _FakeThread)


def test_start_solving_thread_missing_image(app):
    """ID inexistente devolve False sem criar thread nem job."""
    assert start_solving_thread(app, 999999) is False


def test_start_solving_thread_when_lock_busy(app, tmp_path):
    """Solve já em curso (lock não adquirido) devolve False."""
    _, image = _make_image(tmp_path)
    with patch.object(solver_module.BackgroundJobService, "acquire", return_value=None):
        assert start_solving_thread(app, image.id) is False


def test_start_solving_thread_auto_mode(app, tmp_path):
    """Modo auto: thread criada com o user da imagem e estado 'running_auto'."""
    user, image = _make_image(tmp_path)
    with (
        patch.object(solver_module.BackgroundJobService, "acquire", return_value=MagicMock()),
        _patch_thread(),
    ):
        assert start_solving_thread(app, image.id) is True
    assert len(_FakeThread.instances) == 1
    thread = _FakeThread.instances[0]
    assert thread.daemon is True
    assert thread.args[1] == image.id
    # user_id None → usa o user da imagem (regressão do DetachedInstanceError)
    assert thread.args[2] == user.id
    assert thread.args[3] is None
    db.session.refresh(image)
    assert image.astrometry_job_id == "running_auto"


def test_start_solving_thread_offline_forces_astap(app, tmp_path):
    """Modo offline força ASTAP; o user explícito tem prioridade."""
    user, image = _make_image(tmp_path, name="off.fits", user_name="off_user")
    with (
        patch.object(solver_module.BackgroundJobService, "acquire", return_value=MagicMock()),
        _patch_thread(),
    ):
        assert start_solving_thread(app, image.id, mode="offline", user_id=42) is True
    thread = _FakeThread.instances[0]
    assert thread.args[2] == 42
    assert thread.args[3] == "ASTAP"


def test_start_solving_thread_online_forces_net(app, tmp_path):
    """Modo online força Astrometry.net."""
    _, image = _make_image(tmp_path, name="on.fits", user_name="on_user")
    with (
        patch.object(solver_module.BackgroundJobService, "acquire", return_value=MagicMock()),
        _patch_thread(),
    ):
        assert start_solving_thread(app, image.id, mode="online") is True
    thread = _FakeThread.instances[0]
    assert thread.args[3] == "ASTROMETRY_NET"
