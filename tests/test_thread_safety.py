# SPDX-License-Identifier: GPL-2.0-only
"""Testes de concorrência e thread-safety para tarefas em segundo plano.

A arquitetura atual coordena as tarefas através da tabela persistente
``background_jobs`` (``BackgroundJobService``), partilhada entre threads e
workers. A galeria mantém um espelho em memória (``ingest_lock``/
``ingest_status``) para compatibilidade, cuja segurança de acesso também é
aqui validada.
"""

from __future__ import annotations

import threading

import pytest

from app.backup.routes import get_backup_status, get_seestar_usb_status
from app.gallery.routes import get_ingest_status, ingest_lock, ingest_status


@pytest.fixture
def file_app(tmp_path, monkeypatch):
    """App com BD em ficheiro (WAL + busy timeout) para concorrência real entre threads."""
    import config

    db_file = tmp_path / "thread_safety.db"
    monkeypatch.setattr(config.TestingConfig, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{db_file}")

    from app import create_app, db

    app = create_app("testing")
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        # Fecha as ligações ao DB em ficheiro de imediato (as threads de teste
        # já foram unidas). Se as conexões ficassem abertas para o recolector,
        # a finalização sqlite3 poderia correr durante o engine.dispose() de
        # outro teste e provocar um SIGSEGV intermitente no CI; um dispose
        # determinístico elimina as ligações nesta thread, antes do GC.
        db.engine.dispose()


def test_concurrent_acquire_only_one_winner(file_app):
    """Vários threads a adquirir o mesmo lock: exatamente um deve ganhar."""
    results: list[bool] = []
    results_lock = threading.Lock()
    n_threads = 8
    barrier = threading.Barrier(n_threads)

    def worker(index: int) -> None:
        with file_app.app_context():
            from app.jobs import BackgroundJobService

            barrier.wait()
            job = BackgroundJobService.acquire(
                job_type="backup",
                resource_key="concurrent_lock_test",
                initial_result=f"thread-{index}",
            )
            with results_lock:
                results.append(job is not None)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == n_threads
    assert sum(results) == 1


def test_concurrent_backup_status_access(file_app):
    """Escritas e leituras concorrentes do estado de backup não levantam erros.

    A contenção é esperada: o lock atómico permite que apenas um writer de
    cada vez hold a chave, pelo que ``acquire`` pode devolver ``None`` sem
    erro. O invariante validado é a consistência final do estado.
    """
    errors: list[Exception] = []
    acquired = threading.Semaphore(0)

    def writer(round_id: int) -> None:
        try:
            with file_app.app_context():
                from app.jobs import BackgroundJobService

                job = BackgroundJobService.acquire(
                    job_type="backup",
                    resource_key="status_write_test",
                    initial_result="Em curso...",
                )
                if job is None:
                    # Lock tomado por outro thread: comportamento correcto.
                    return
                acquired.release()
                BackgroundJobService.finish(
                    "status_write_test",
                    status="completed",
                    last_result=f"Resultado {round_id}",
                    last_count=round_id,
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def reader() -> None:
        try:
            with file_app.app_context():
                for _ in range(50):
                    st = get_backup_status()
                    assert isinstance(st, dict)
                    assert "running" in st
                    assert "last_result" in st
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)] + [
        threading.Thread(target=reader) for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    # Pelo menos uma escrita completa concluiu e o estado final é consistente
    assert acquired.acquire(timeout=1)
    with file_app.app_context():
        from app.jobs import BackgroundJobService

        final = BackgroundJobService.get_status(
            "status_write_test", default_result="Nenhuma cópia efetuada."
        )
        assert final["running"] is False
        assert final["status"] == "completed"


def test_concurrent_seestar_usb_status_access(file_app):
    """Leitura concorrente do estado do Seestar USB (BD partilhada) é segura."""
    errors: list[Exception] = []

    def reader() -> None:
        try:
            with file_app.app_context():
                for _ in range(50):
                    st = get_seestar_usb_status()
                    assert isinstance(st, dict)
                    assert "running" in st
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors


def test_concurrent_ingest_status_mirror_access():
    """O espelho em memória da galeria é protegido por lock e leituras são atómicas."""
    errors: list[Exception] = []

    def writer() -> None:
        try:
            for i in range(100):
                with ingest_lock:
                    ingest_status["running"] = i % 2 == 0
                    ingest_status["last_count"] = i
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(100):
                # Sem contexto de app, get_ingest_status devolve o snapshot em memória
                st = get_ingest_status()
                assert isinstance(st, dict)
                assert "last_count" in st
        except Exception as exc:  # noqa: BLE001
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
