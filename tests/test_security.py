# SPDX-License-Identifier: GPL-2.0-only
"""Testes do módulo de segurança: política de passwords, rate limiter e SSRF."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest
from flask import Flask

from app.security import SlidingWindowRateLimiter, validate_password_policy
from app.utils import _is_safe_url

# ---------------------------------------------------------------------------
# Política de passwords
# ---------------------------------------------------------------------------


def test_password_policy_rejects_weak():
    assert validate_password_policy("curt") == [
        "A palavra-passe deve ter pelo menos 8 caracteres.",
        "A palavra-passe deve combinar pelo menos uma letra e um algarismo.",
    ]
    assert validate_password_policy("1234567890123") == [
        "A palavra-passe deve combinar pelo menos uma letra e um algarismo."
    ]
    assert validate_password_policy("apenasletrasaaaa") == [
        "A palavra-passe deve combinar pelo menos uma letra e um algarismo."
    ]
    assert validate_password_policy("12345678") == [
        "A palavra-passe escolhida é demasiado comum.",
        "A palavra-passe deve combinar pelo menos uma letra e um algarismo.",
    ]
    assert validate_password_policy("password", username="password") == [
        "A palavra-passe escolhida é demasiado comum.",
        "A palavra-passe não pode ser igual ao nome de utilizador.",
        "A palavra-passe deve combinar pelo menos uma letra e um algarismo.",
    ]
    assert validate_password_policy("password1234", email="password1234") == [
        "A palavra-passe não pode ser igual ao endereço de e-mail.",
    ]
    assert validate_password_policy("Seguro123") == []


def test_password_policy_requires_content():
    assert validate_password_policy("") == ["A palavra-passe é obrigatória."]
    assert validate_password_policy(None) == ["A palavra-passe é obrigatória."]


# ---------------------------------------------------------------------------
# Rate limiter em memória (caminho original)
# ---------------------------------------------------------------------------


def test_rate_limiter_memory_basic():
    limiter = SlidingWindowRateLimiter()
    allowed, retry = limiter.check("test_key", limit=3, window_seconds=60)
    assert allowed is True
    assert retry == 0

    assert limiter.check("test_key", limit=3, window_seconds=60)[0] is True
    assert limiter.check("test_key", limit=3, window_seconds=60)[0] is True
    # Quarto tentativa deve ser bloqueada
    allowed, retry = limiter.check("test_key", limit=3, window_seconds=60)
    assert allowed is False
    assert retry > 0

    limiter.reset("test_key")
    allowed, _ = limiter.check("test_key", limit=3, window_seconds=60)
    assert allowed is True


def test_rate_limiter_memory_reset_all():
    limiter = SlidingWindowRateLimiter()
    limiter.check("key_a", limit=5, window_seconds=60)
    limiter.check("key_b", limit=5, window_seconds=60)
    limiter.reset()
    allowed, _ = limiter.check("key_a", limit=5, window_seconds=60)
    assert allowed is True


# ---------------------------------------------------------------------------
# Rate limiter SQLite (caminho process-safe)
# ---------------------------------------------------------------------------


def test_rate_limiter_sqlite_basic():
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "test_rl.db"
        app = Flask(__name__)
        app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path}"

        limiter = SlidingWindowRateLimiter()
        limiter.init_app(app, str(db_path))

        try:
            allowed, retry = limiter.check("db_key", limit=2, window_seconds=60)
            assert allowed is True
            assert retry == 0

            assert limiter.check("db_key", limit=2, window_seconds=60)[0] is True
            # Limite atingido
            allowed, retry = limiter.check("db_key", limit=2, window_seconds=60)
            assert allowed is False
            assert retry > 0

            # Reset individual
            limiter.reset("db_key")
            allowed, _ = limiter.check("db_key", limit=2, window_seconds=60)
            assert allowed is True

            # Reset total
            limiter.check("other_key", limit=2, window_seconds=60)
            limiter.reset()
            allowed, _ = limiter.check("other_key", limit=2, window_seconds=60)
            assert allowed is True
        finally:
            limiter.close()


def test_rate_limiter_sqlite_in_memory_skipped():
    limiter = SlidingWindowRateLimiter()
    limiter.init_app(Flask(__name__), "sqlite:///:memory:")
    # Deve manter caminho em memória (sem _db_conn)
    assert limiter._db_conn is None
    allowed, _ = limiter.check("mem_key", limit=5, window_seconds=60)
    assert allowed is True


def test_rate_limiter_sqlite_persists_across_instances(tmp_path):
    """Verifica que o rate limiter SQLite é partilhado entre instâncias da app."""
    db_path = tmp_path / "shared_rl.db"

    from app.security import rate_limiter

    # Reset para garantir estado limpo
    rate_limiter.close()

    app1 = Flask(__name__)
    app1.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path}"
    rate_limiter.init_app(app1, str(db_path))

    try:
        rate_limiter.check("shared", limit=2, window_seconds=60)
        rate_limiter.check("shared", limit=2, window_seconds=60)

        # Segunda instância com o mesmo limiter vê os limites atingidos
        app2 = Flask(__name__)
        app2.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path}"
        rate_limiter.init_app(app2, str(db_path))

        allowed, _ = rate_limiter.check("shared", limit=2, window_seconds=60)
        assert allowed is False  # já tem 2 eventos
    finally:
        rate_limiter.close()


def test_rate_limiter_sqlite_fallback_on_error():
    """Se o SQLite falhar, o rate limiter permite (fallback seguro)."""
    limiter = SlidingWindowRateLimiter()
    limiter._db_conn = sqlite3.connect(":memory:")  # conn inválida para operações reais
    limiter._db_conn.execute("ATTACH ':memory:' AS dummy")  # cria conexão válida mas sem tabela

    allowed, _ = limiter.check("no_table", limit=1, window_seconds=60)
    assert allowed is True  # fallback: permitir

    limiter.close()


# ---------------------------------------------------------------------------
# SSRF: filtro de URLs internas (_is_safe_url)
# ---------------------------------------------------------------------------


def test_is_safe_url_blocks_ipv4_mapped_loopback():
    """SEC-02: representações IPv4-mapped IPv6 não podem contornar o filtro SSRF."""
    assert _is_safe_url("http://[::ffff:127.0.0.1]/") is False
    assert _is_safe_url("http://[::ffff:169.254.169.254]/") is False


def test_is_safe_url_blocks_reserved_and_allows_public():
    """IPs privados/reservados/loopback são bloqueados; públicos são permitidos."""
    assert _is_safe_url("http://127.0.0.1/") is False
    assert _is_safe_url("http://10.0.0.1/") is False
    assert _is_safe_url("http://192.168.1.1/") is False
    assert _is_safe_url("http://169.254.169.254/") is False
    assert _is_safe_url("http://100.64.0.1/") is False
    assert _is_safe_url("http://[::1]/") is False
    assert _is_safe_url("http://1.1.1.1/") is True
    assert _is_safe_url("http://[2606:4700::1]/") is True


def test_is_safe_url_blocks_unsafe_schemes_and_localhost():
    """Esquemas não HTTP(S) e o nome localhost são rejeitados."""
    assert _is_safe_url("file:///etc/passwd") is False
    assert _is_safe_url("ftp://1.1.1.1/") is False
    assert _is_safe_url("http://localhost/") is False


# ---------------------------------------------------------------------------
# SSRF: ramos defensivos do resolutor de nomes
# ---------------------------------------------------------------------------


def test_is_safe_url_sintaxe_ipv6_invalida_e_bloqueada():
    """Uma sintaxe IPv6 malformada faz o urlparse rebentar; é rejeitada."""
    assert _is_safe_url("http://[inválido") is False


def test_is_safe_url_hostname_ausente_e_bloqueado():
    """Uma URL sem anfitrião é rejeitada."""
    assert _is_safe_url("http://") is False


def test_is_safe_url_getaddrinfo_vazio_e_bloqueado(monkeypatch):
    """Se a resolução não devolver resultados, o pedido é bloqueado."""
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    assert _is_safe_url("http://example.com/") is False


def test_is_safe_url_hostname_resolvido_para_privado_e_bloqueado(monkeypatch):
    """Um nome que resolva para IP privado é bloqueado."""
    import socket

    infos = [(2, 1, 6, "", ("10.0.0.5", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: infos)
    assert _is_safe_url("http://example.com/") is False


def test_is_safe_url_hostname_resolvido_para_publico_e_permitido(monkeypatch):
    """Um nome que resolva para IP público é permitido."""
    import socket

    infos = [(2, 1, 6, "", ("93.184.216.34", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: infos)
    assert _is_safe_url("http://example.com/") is True


def test_is_safe_url_entradas_invalidas_do_getaddrinfo_sao_ignoradas(monkeypatch):
    """Entradas malformadas (ValueError/IndexError) são ignoradas; o resto conta."""
    import socket

    infos = [
        (2, 1, 6, "", ("não-é-um-ip", 0)),  # ValueError → ignorado
        (2, 1, 6, "", ()),  # IndexError → ignorado
        (2, 1, 6, "", ("93.184.216.34", 0)),  # público → permitido
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: infos)
    assert _is_safe_url("http://example.com/") is True


def test_is_safe_url_erro_de_resolucao_e_bloqueado(monkeypatch):
    """Uma falha de DNS (gaierror) bloqueia o pedido."""
    import socket

    def _falha(*args, **kwargs):
        raise socket.gaierror("falha de resolução")

    monkeypatch.setattr(socket, "getaddrinfo", _falha)
    assert _is_safe_url("http://example.com/") is False


def test_password_policy_rejeita_muito_longa():
    """Palavras-passe acima do limite máximo são rejeitadas."""
    from app.security import MAX_PASSWORD_LENGTH

    erros = validate_password_policy("Aa1" + "x" * MAX_PASSWORD_LENGTH)
    assert f"A palavra-passe não pode exceder {MAX_PASSWORD_LENGTH} caracteres." in erros


def test_rate_limiter_memoria_remove_eventos_expirados():
    """Eventos fora da janela são descartados antes da contagem."""
    import time

    limiter = SlidingWindowRateLimiter()
    antigo = time.monotonic() - 120  # fora da janela de 60 s
    limiter._events["chave"].extend([antigo, antigo + 1.0])
    permitido, retry = limiter.check("chave", limit=1, window_seconds=60)
    assert permitido is True
    assert retry == 0
    # Só o evento novo sobrevive.
    assert len(limiter._events["chave"]) == 1


def test_rate_limiter_init_app_com_uri_vazia_mantem_memoria():
    """Uma URI 'sqlite:///' sem ficheiro mantém o limiter em memória."""
    limiter = SlidingWindowRateLimiter()
    limiter.init_app(Flask(__name__), "sqlite:///")
    assert limiter._db_conn is None


def test_rate_limiter_check_db_sem_ligacao_levantes_erro():
    """Chamar _check_db sem init_app é um erro de programação visível."""
    limiter = SlidingWindowRateLimiter()
    with pytest.raises(RuntimeError, match="init_app"):
        limiter._check_db("chave", limit=1, window_seconds=60)


def test_rate_limiter_reset_sem_ligacao_e_com_erro_operacional():
    """_reset_db tolera ausência de ligação e OperationalError na BD."""
    from unittest.mock import MagicMock, patch

    limiter = SlidingWindowRateLimiter()
    # Sem ligação: nada a fazer, sem exceção.
    limiter._reset_db()

    # Com ligação simulada cujo DELETE falha: o erro é engolido.
    with patch("app.security.sqlite3.connect") as mock_connect:
        mock_connect.return_value = MagicMock()
        limiter.init_app(Flask(__name__), "sqlite:///falso.db")
        assert limiter._db_conn is not None
        limiter._db_conn.execute.side_effect = sqlite3.OperationalError("no such table")
        limiter.reset()  # não deve levantar exceção

        # close() também tolera falhas no fechamento da ligação.
        limiter._db_conn.close.side_effect = RuntimeError("falha ao fechar")
        limiter.close()
        assert limiter._db_conn is None
