# SPDX-License-Identifier: GPL-2.0-only
"""Utilitários de política de palavras-passe e protecção contra força bruta (rate limiting)."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import TYPE_CHECKING

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

COMMON_WEAK_PASSWORDS = frozenset(
    {
        "12345678",
        "123456789",
        "1234567890",
        "password",
        "password123",
        "qwerty123",
        "admin123",
        "astrotools",
        "letmein123",
    }
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from flask import Flask


def validate_password_policy_items(
    password: str | None,
    *,
    username: str | None = None,
    email: str | None = None,
) -> list[tuple[str, dict[str, object]]]:
    """Valida a política e devolve ``(chave i18n, variáveis)`` por violação.

    Fonte única das violações da política: ``validate_password_policy``
    deriva as strings PT a partir daqui (mantendo a API antiga) e as rotas
    usam estas chaves com ``flash_i18n`` para mensagens traduzíveis.
    """
    items: list[tuple[str, dict[str, object]]] = []
    if not password:
        return [("password_required", {})]

    if len(password) < MIN_PASSWORD_LENGTH:
        items.append(("password_too_short", {"min": MIN_PASSWORD_LENGTH}))
    if len(password) > MAX_PASSWORD_LENGTH:
        items.append(("password_too_long", {"max": MAX_PASSWORD_LENGTH}))
    if password.lower() in COMMON_WEAK_PASSWORDS:
        items.append(("password_too_common", {}))
    if username and username.strip() and password.strip().lower() == username.strip().lower():
        items.append(("password_equals_username", {}))
    if email and email.strip() and password.strip().lower() == email.strip().lower():
        items.append(("password_equals_email", {}))
    if not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password):
        items.append(("password_needs_letter_digit", {}))
    return items


# Mensagens PT (fallback visível e API antiga) por chave de violação.
_PASSWORD_MESSAGE_PT: dict[str, str] = {
    "password_required": "A palavra-passe é obrigatória.",
    "password_too_short": f"A palavra-passe deve ter pelo menos {MIN_PASSWORD_LENGTH} caracteres.",
    "password_too_long": f"A palavra-passe não pode exceder {MAX_PASSWORD_LENGTH} caracteres.",
    "password_too_common": "A palavra-passe escolhida é demasiado comum.",
    "password_equals_username": "A palavra-passe não pode ser igual ao nome de utilizador.",
    "password_equals_email": "A palavra-passe não pode ser igual ao endereço de e-mail.",
    "password_needs_letter_digit": "A palavra-passe deve combinar pelo menos uma letra e um algarismo.",
}


def password_policy_message(key: str, params: dict[str, object] | None = None) -> str:
    """Devolve a mensagem PT de uma violação da política (fallback i18n)."""
    template = _PASSWORD_MESSAGE_PT[key]
    return template.format(**params) if params else template


def validate_password_policy(
    password: str | None,
    *,
    username: str | None = None,
    email: str | None = None,
) -> list[str]:
    """Valida a força mínima de uma palavra-passe segundo a política do AstroTools."""
    return [
        password_policy_message(key, params)
        for key, params in validate_password_policy_items(password, username=username, email=email)
    ]


class SlidingWindowRateLimiter:
    """Limitador de pedidos em janela deslizante thread-safe e process-safe.

    Por defeito usa memória partilhada por thread (``threading.Lock``).
    Quando ligado a uma base de dados SQLite via ``init_app``, passa a usar
    uma tabela persistente que protege contra ataques multi-worker (Gunicorn).
    """

    RATE_LIMIT_TABLE = """
        CREATE TABLE IF NOT EXISTS rate_limit_events (
            key   TEXT NOT NULL,
            ts    REAL NOT NULL,
            PRIMARY KEY (key, ts)
        )
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._db_conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------
    # In-memory path
    # ------------------------------------------------------------------

    def check(self, key: str, *, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Regista uma tentativa e indica se é permitida e os segundos até desbloqueio."""
        if self._db_conn is not None:
            return self._check_db(key, limit=limit, window_seconds=window_seconds)
        return self._check_mem(key, limit=limit, window_seconds=window_seconds)

    def reset(self, key: str | None = None) -> None:
        """Limpa o histórico de tentativas (total ou para uma chave específica)."""
        if self._db_conn is not None:
            self._reset_db(key)
            return
        with self._lock:
            if key is None:
                self._events.clear()
            else:
                self._events.pop(key, None)

    # ------------------------------------------------------------------
    # In-memory helpers
    # ------------------------------------------------------------------

    def _check_mem(self, key: str, *, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._events[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(bucket[0] + window_seconds - now) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0

    # ------------------------------------------------------------------
    # SQLite path
    # ------------------------------------------------------------------

    def init_app(self, app: Flask, db_uri: str) -> None:
        """Liga o rate limiter a uma base de dados SQLite.

        Ignora bases de dados em memória (:memory:) para manter a compatibilidade
        com testes que usam SQLite em memória.
        """
        if self._db_conn is not None:
            logger.warning("Rate limiter já ligado a uma BD; ignorar init_app repetido.")
            return

        if ":memory:" in db_uri:
            logger.info("Rate limiter mantém cache em memória (BD :memory: detetada)")
            return

        db_file = db_uri.replace("sqlite:///", "")
        if not db_file:
            logger.info("URI de BD vazio; rate limiter em memória")
            return

        # Garantir que o directório da base de dados existe
        Path(db_file).parent.mkdir(parents=True, exist_ok=True)

        self._db_conn = sqlite3.connect(db_file, timeout=10, check_same_thread=False)
        self._db_conn.execute("PRAGMA journal_mode=WAL")
        self._db_conn.execute("PRAGMA busy_timeout=5000")
        self._db_conn.executescript(self.RATE_LIMIT_TABLE)
        self._db_conn.commit()
        logger.info("Rate limiter ligado a SQLite (%s)", db_file)

    def _check_db(self, key: str, *, limit: int, window_seconds: int) -> tuple[bool, int]:
        if self._db_conn is None:
            raise RuntimeError("init_app não foi chamado antes de usar o rate limiter.")

        now = time.time()  # relógio de parede: consistente entre processos/workers
        cutoff = now - window_seconds

        try:
            with self._lock:
                conn = self._db_conn

                # Remover eventos expirados
                conn.execute(
                    "DELETE FROM rate_limit_events WHERE key = ? AND ts <= ?",
                    (key, cutoff),
                )

                # Contar eventos restantes e obter os mais antigos
                cursor = conn.execute(
                    "SELECT ts FROM rate_limit_events WHERE key = ? ORDER BY ts ASC LIMIT ?",
                    (key, limit),
                )
                rows = cursor.fetchall()

                if len(rows) >= limit:
                    oldest = rows[0][0]
                    retry_after = max(1, int(oldest + window_seconds - now) + 1)
                    return False, retry_after

                # Inserir o evento actual
                conn.execute(
                    "INSERT INTO rate_limit_events (key, ts) VALUES (?, ?)",
                    (key, now),
                )
                conn.commit()
                return True, 0

        except sqlite3.Error as exc:
            logger.error("Rate limiter SQLite indisponível (%s); a usar memória.", exc)
            return self._check_mem(key, limit=limit, window_seconds=window_seconds)

    def _reset_db(self, key: str | None = None) -> None:
        if self._db_conn is None:
            return
        try:
            if key is None:
                self._db_conn.execute("DELETE FROM rate_limit_events")
            else:
                self._db_conn.execute("DELETE FROM rate_limit_events WHERE key = ?", (key,))
            self._db_conn.commit()
        except sqlite3.OperationalError:
            logger.exception("Erro ao resetar rate limiter SQLite")

    def prune_events(self, older_than_seconds: float) -> int:
        """Remove eventos de rate limit mais antigos que a idade indicada.

        A limpeza automática do caminho SQLite só remove eventos da própria
        chave a cada verificação; chaves que deixam de ser usadas (ex.: IPs
        rotativos) acumulavam linhas para sempre. Esta purga global é usada
        pela manutenção periódica (``app.maintenance`` /
        ``scripts/maintenance.py``). Devolve o número de eventos removidos.
        """
        age = max(0.0, float(older_than_seconds))
        if self._db_conn is not None:
            try:
                cutoff = time.time() - age
                with self._lock:
                    cursor = self._db_conn.execute(
                        "DELETE FROM rate_limit_events WHERE ts <= ?",
                        (cutoff,),
                    )
                    self._db_conn.commit()
                return int(cursor.rowcount or 0)
            except sqlite3.Error as exc:
                logger.error("Purga global de rate_limit_events falhou: %s", exc)
                return 0

        # Caminho em memória: o relógio é monotónico, coerente com _check_mem.
        cutoff = time.monotonic() - age
        removed = 0
        with self._lock:
            for bucket in self._events.values():
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
                    removed += 1
        return removed

    def close(self) -> None:
        """Fecha a ligação SQLite."""
        if self._db_conn is not None:
            try:
                self._db_conn.close()
            except Exception:
                pass
            self._db_conn = None


rate_limiter = SlidingWindowRateLimiter()
