# SPDX-License-Identifier: GPL-2.0-only
"""Utilitários de política de palavras-passe e proteção contra força bruta (rate limiting)."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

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


def validate_password_policy(
    password: str | None,
    *,
    username: str | None = None,
    email: str | None = None,
) -> list[str]:
    """Valida a força mínima de uma palavra-passe segundo a política do AstroTools."""
    errors: list[str] = []
    if not password:
        return ["A palavra-passe é obrigatória."]

    if len(password) < MIN_PASSWORD_LENGTH:
        errors.append(f"A palavra-passe deve ter pelo menos {MIN_PASSWORD_LENGTH} caracteres.")
    if len(password) > MAX_PASSWORD_LENGTH:
        errors.append(f"A palavra-passe não pode exceder {MAX_PASSWORD_LENGTH} caracteres.")
    if password.lower() in COMMON_WEAK_PASSWORDS:
        errors.append("A palavra-passe escolhida é demasiado comum.")
    if username and username.strip() and password.strip().lower() == username.strip().lower():
        errors.append("A palavra-passe não pode ser igual ao nome de utilizador.")
    if email and email.strip() and password.strip().lower() == email.strip().lower():
        errors.append("A palavra-passe não pode ser igual ao endereço de e-mail.")
    if not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password):
        errors.append("A palavra-passe deve combinar pelo menos uma letra e um algarismo.")
    return errors


class SlidingWindowRateLimiter:
    """Limitador de pedidos em janela deslizante thread-safe para endpoints críticos."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, *, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Regista uma tentativa e indica se é permitida e os segundos até desbloqueio."""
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

    def reset(self, key: str | None = None) -> None:
        """Limpa o histórico de tentativas (total ou para uma chave específica)."""
        with self._lock:
            if key is None:
                self._events.clear()
            else:
                self._events.pop(key, None)


rate_limiter = SlidingWindowRateLimiter()
