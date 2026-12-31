# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos endpoints públicos de saúde /healthz e /readyz.

O /healthz é liveness pura (sem BD); o /readyz verifica a base de dados e
deve devolver 503 em falha. Ambos são públicos (sem login) e passam pelos
headers de segurança globais.
"""

import types

import app.health.routes as health_routes


def test_healthz_publico_devolve_ok(client):
    """GET /healthz é público, leve e devolve JSON 200."""
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.is_json
    assert resp.get_json() == {"status": "ok"}
    # Headers de segurança globais também se aplicam às sondas.
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert "Content-Security-Policy" in resp.headers


def test_healthz_nao_requer_sessao(client):
    """Sem autenticação não há redirecionamento para o login."""
    resp = client.get("/healthz")
    assert resp.status_code != 302
    assert b"/auth/login" not in resp.data


def test_readyz_bd_acessivel(client):
    """Com a BD em memória funcional, /readyz devolve 200 e database=ok."""
    resp = client.get("/readyz")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["status"] == "ready"
    assert payload["checks"]["database"] == "ok"


def test_readyz_bd_em_falha_devolve_503(client, monkeypatch):
    """Se o SELECT 1 falhar, /readyz devolve 503 sem propagar exceção."""

    class _SessaoFalha:
        def execute(self, *_args, **_kwargs):
            raise RuntimeError("database is locked")

        def rollback(self):
            pass

    fake_db = types.SimpleNamespace(session=_SessaoFalha())
    monkeypatch.setattr(health_routes, "db", fake_db)

    resp = client.get("/readyz")
    assert resp.status_code == 503
    payload = resp.get_json()
    assert payload["status"] == "not_ready"
    assert payload["checks"]["database"] == "error"


def test_healthz_nao_toca_na_bd(client, monkeypatch):
    """O /healthz não executa qualquer query à base de dados."""

    class _SessaoVigiada:
        def execute(self, *_args, **_kwargs):
            raise AssertionError("healthz não deve aceder à BD")

    fake_db = types.SimpleNamespace(session=_SessaoVigiada())
    monkeypatch.setattr(health_routes, "db", fake_db)

    resp = client.get("/healthz")
    assert resp.status_code == 200
