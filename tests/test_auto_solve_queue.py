# SPDX-License-Identifier: GPL-2.0-only
"""Testes da fila de plate solving automático com concorrência limitada (R2-5).

A implementação anterior criava uma thread (e um subprocesso ASTAP) por
imagem, o que bloqueou o Raspberry Pi numa importação de 1000 imagens. O
``schedule_auto_solve`` atual usa um ``ThreadPoolExecutor`` cujo limite de
concorrência vem de ``AUTO_SOLVE_MAX_WORKERS``.
"""

import threading
import time

import pytest

from app import db
from app.astrometry import solver as solver_module
from app.models import GalleryImage, User


@pytest.fixture(autouse=True)
def reset_executor():
    """Garante que o pool global não vaza entre testes."""
    yield
    executor = solver_module._solve_executor
    solver_module._solve_executor = None
    if executor is not None:
        executor.shutdown(wait=False)


def _make_image(app, tmp_path, name="alvo.fits"):
    """Cria um utilizador e uma imagem de teste com ficheiro real em disco."""
    ficheiro = tmp_path / name
    ficheiro.write_bytes(b"FITSDUMMY")
    with app.app_context():
        user = User(username=f"user_{name}", email=f"{name}@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.flush()
        image = GalleryImage(
            filename=name,
            filepath=str(ficheiro),
            user_id=user.id,
        )
        db.session.add(image)
        db.session.commit()
        return image.id


def test_schedule_auto_solve_limits_concurrency(app, tmp_path, monkeypatch):
    """O pool nunca executa mais solves do que AUTO_SOLVE_MAX_WORKERS."""
    ids = [_make_image(app, tmp_path, f"img{i}.fits") for i in range(6)]
    app.config["AUTO_SOLVE_MAX_WORKERS"] = 2

    lock = threading.Lock()
    state = {"active": 0, "max_active": 0, "done": 0}

    def fake_pipeline(flask_app, image_id, user_id=None, force_method=None):
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        time.sleep(0.05)
        with lock:
            state["active"] -= 1
            state["done"] += 1

    monkeypatch.setattr(solver_module, "solve_pipeline_background", fake_pipeline)

    queued = solver_module.schedule_auto_solve(app, ids)
    assert queued == 6

    deadline = time.time() + 10
    while state["done"] < 6 and time.time() < deadline:
        time.sleep(0.02)
    assert state["done"] == 6
    assert state["max_active"] <= 2


def test_schedule_auto_solve_empty_list(app):
    """Lista vazia não enfileira nada nem toca no pool."""
    assert solver_module.schedule_auto_solve(app, []) == 0


def test_schedule_auto_solve_skips_missing_images(app, tmp_path):
    """IDs inexistentes ou sem ficheiro em disco são ignorados."""
    ids = [_make_image(app, tmp_path, "boa.fits")]
    queued = solver_module.schedule_auto_solve(app, ids + [99999])
    assert queued == 1


def test_schedule_auto_solve_never_duplicates_running(app, tmp_path, monkeypatch):
    """Um solve já em curso não é enfileirado duas vezes (lock atómico)."""
    image_id = _make_image(app, tmp_path)

    started = threading.Event()
    release = threading.Event()

    def fake_pipeline(flask_app, img_id, user_id=None, force_method=None):
        started.set()
        release.wait(timeout=5)

    monkeypatch.setattr(solver_module, "solve_pipeline_background", fake_pipeline)

    assert solver_module.schedule_auto_solve(app, [image_id]) == 1
    assert started.wait(timeout=5)
    # Segunda tentativa enquanto o primeiro solve corre: o lock existe.
    assert solver_module.schedule_auto_solve(app, [image_id]) == 0
    release.set()
