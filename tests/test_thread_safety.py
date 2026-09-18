# SPDX-License-Identifier: GPL-2.0-only
"""Testes de segurança de concorrência e thread-safety para tarefas em segundo plano."""

import threading

from app.backup.routes import (
    backup_lock,
    backup_status,
    get_backup_status,
    get_seestar_usb_status,
    seestar_usb_lock,
    seestar_usb_status,
)
from app.gallery.routes import (
    get_ingest_status,
    ingest_lock,
    ingest_status,
)


def test_concurrent_backup_status_access():
    """Valida o acesso seguro e concorrente aos dicionários de estado de backup."""
    errors = []

    def writer():
        try:
            for i in range(100):
                with backup_lock:
                    backup_status["running"] = i % 2 == 0
                    backup_status["last_result"] = f"Resultado {i}"
        except Exception as e:
            errors.append(e)

    def reader():
        try:
            for _ in range(100):
                st = get_backup_status()
                assert isinstance(st, dict)
                assert "running" in st
                assert "last_result" in st
        except Exception as e:
            errors.append(e)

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


def test_concurrent_seestar_usb_status_access():
    """Valida o acesso seguro e concorrente ao estado do Seestar USB."""
    errors = []

    def writer():
        try:
            for i in range(100):
                with seestar_usb_lock:
                    seestar_usb_status["running"] = i % 2 == 0
                    seestar_usb_status["last_result"] = f"Transferência {i}"
        except Exception as e:
            errors.append(e)

    def reader():
        try:
            for _ in range(100):
                st = get_seestar_usb_status()
                assert isinstance(st, dict)
                assert "running" in st
        except Exception as e:
            errors.append(e)

    threads = [
        threading.Thread(target=writer),
        threading.Thread(target=reader),
    ]

    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors


def test_concurrent_ingest_status_access():
    """Valida o acesso concorrente ao estado de ingestão da galeria."""
    errors = []

    def writer():
        try:
            for i in range(100):
                with ingest_lock:
                    ingest_status["running"] = i % 2 == 0
                    ingest_status["last_count"] = i
        except Exception as e:
            errors.append(e)

    def reader():
        try:
            for _ in range(100):
                st = get_ingest_status()
                assert isinstance(st, dict)
                assert "last_count" in st
        except Exception as e:
            errors.append(e)

    threads = [
        threading.Thread(target=writer),
        threading.Thread(target=reader),
    ]

    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
