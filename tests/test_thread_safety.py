# SPDX-License-Identifier: GPL-2.0-only
"""Testes de segurança de concorrência e thread-safety para tarefas em segundo plano.

O estado global antigo (dicionários + ``threading.Lock``) foi substituído por
locks atómicos persistentes na tabela ``background_jobs`` via
``BackgroundJobService``. Os testes de backup/USB usam uma base de dados em
ficheiro e um contexto de aplicação por thread para partilharem estado real.
"""

import threading

import pytest

import config
from app import create_app, db
from app.backup.routes import get_backup_status, get_seestar_usb_status
from app.backup.sync import BACKUP_JOB_KEY
from app.gallery.routes import (
    get_ingest_status,
    ingest_lock,
    ingest_status,
)
from app.jobs import BackgroundJobService


@pytest.fixture
def file_db_app(tmp_path, monkeypatch):
    """App com base de dados em ficheiro para partilha de estado entre threads."""
    db_file = tmp_path / "thread_safety.db"
    monkeypatch.setattr(config.TestingConfig, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_file}")
    app = create_app("testing")
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


def test_concurrent_backup_lock_acquisition(file_db_app):
    """De N aquisições concorrentes do lock de backup, apenas uma vence."""
    n_threads = 4
    won: list[bool] = []
    barrier = threading.Barrier(n_threads)

    def worker():
        # Cada thread precisa do seu próprio contexto de aplicação (sessão própria).
        with file_db_app.app_context():
            barrier.wait()
            job = BackgroundJobService.acquire(
                job_type="backup", resource_key=BACKUP_JOB_KEY, user_id=None
            )
            won.append(job is not None)

    threads = [threading.Thread(target=worker) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert won.count(True) == 1
    assert won.count(False) == n_threads - 1
    status = get_backup_status()
    assert status["running"] is True
    BackgroundJobService.finish(BACKUP_JOB_KEY, status="completed", last_result="Concluído")


def test_concurrent_backup_status_reads_and_progress_updates(file_db_app):
    """Leituras concorrentes do estado não rebentam durante escritas de progresso."""
    errors: list[BaseException] = []
    BackgroundJobService.acquire(job_type="backup", resource_key=BACKUP_JOB_KEY, user_id=None)

    def writer():
        try:
            with file_db_app.app_context():
                for i in range(50):
                    BackgroundJobService.update_progress(
                        BACKUP_JOB_KEY, last_result=f"Progresso {i}", last_count=i
                    )
        except BaseException as exc:  # noqa: BLE001 — o teste recolhe qualquer falha
            errors.append(exc)

    def reader():
        try:
            with file_db_app.app_context():
                for _ in range(50):
                    st = get_backup_status()
                    assert isinstance(st, dict)
                    assert "running" in st
                    assert "last_result" in st
                    usb = get_seestar_usb_status()
                    assert isinstance(usb, dict)
                    assert "running" in usb
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=writer),
        threading.Thread(target=reader),
        threading.Thread(target=writer),
        threading.Thread(target=reader),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    BackgroundJobService.finish(BACKUP_JOB_KEY, status="completed")


def test_concurrent_ingest_status_access(file_db_app):
    """Valida o acesso concorrente ao estado de ingestão da galeria."""
    errors: list[BaseException] = []

    def writer():
        try:
            for i in range(100):
                with ingest_lock:
                    ingest_status["running"] = i % 2 == 0
                    ingest_status["last_count"] = i
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader():
        try:
            for _ in range(100):
                st = get_ingest_status()
                assert isinstance(st, dict)
                assert "last_count" in st
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=writer),
        threading.Thread(target=reader),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
