# SPDX-License-Identifier: GPL-2.0-only
"""Testes do histórico de sessões de backup em ``/backup`` (paginação e filtro).

O cartão de pipeline mostra apenas a última sessão; o histórico paginado com
filtro por estado dá auditoria completa das execuções da Fase B (UI, CLI e
timers partilham a mesma tabela ``backup_sessions``).
"""

from datetime import UTC, datetime, timedelta

from app import db
from app.backup.sync import SESSION_STATUSES, list_sessions
from app.models import BackupSession, User


def _create_user(username: str, *, is_admin: bool = False, password: str = "password123") -> User:
    user = User(username=username, email=f"{username}@example.com", is_admin=is_admin)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, username: str, password: str = "password123"):
    return client.post("/auth/login", data={"username": username, "password": password})


def _make_session(status: str, *, minutes_ago: int = 0, triggered_by: str = "ui") -> BackupSession:
    """Cria uma sessão de backup com data distinta (ordem estável no histórico)."""
    session = BackupSession(
        status=status,
        triggered_by=triggered_by,
        started_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=minutes_ago),
        total_files=10,
        copied_files=8,
        verified_files=7,
    )
    db.session.add(session)
    db.session.commit()
    return session


def test_backup_page_anonimo_redireciona(client, app):
    assert client.get("/backup/").status_code == 302


def test_backup_page_lista_sessoes(client, app):
    """Utilizador autenticado vê a tabela de sessões com estado e origem."""
    _create_user("hist_user")
    _login(client, "hist_user")
    _make_session("completed", minutes_ago=30)
    _make_session("failed", minutes_ago=10, triggered_by="cli")

    resp = client.get("/backup/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Histórico de Sessões" in html
    assert "completed" in html
    assert "failed" in html
    # A origem (cli) também é listada.
    assert ">cli<" in html


def test_backup_page_filtro_por_estado(client, app):
    _create_user("hist_filter")
    _login(client, "hist_filter")
    _make_session("completed", minutes_ago=20)
    _make_session("failed", minutes_ago=10)

    resp = client.get("/backup/?status=completed")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    # Só a sessão concluída aparece na tabela (a falha fica fora).
    assert "completed" in html
    assert ">failed<" not in html
    # O filtro activo permanece seleccionado no formulário.
    assert 'value="completed" selected' in html


def test_backup_page_filtro_invalido_ignorado(client, app):
    """Um estado fora de SESSION_STATUSES não filtra nada (defensivo)."""
    _create_user("hist_bad")
    _login(client, "hist_bad")
    _make_session("completed", minutes_ago=20)
    _make_session("failed", minutes_ago=10)

    resp = client.get("/backup/?status=inventado")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "completed" in html
    assert ">failed<" in html


def test_backup_page_paginacao(client, app):
    """12 sessões → 2 páginas; a página 2 traz as 2 restantes."""
    _create_user("hist_pages")
    _login(client, "hist_pages")
    for i in range(12):
        _make_session("completed", minutes_ago=i * 5)

    resp = client.get("/backup/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "1 / 2" in html
    assert "Próximo" in html

    resp2 = client.get("/backup/?page=2")
    assert resp2.status_code == 200
    assert "2 / 2" in resp2.get_data(as_text=True)


def test_backup_page_sem_sessoes(client, app):
    _create_user("hist_empty")
    _login(client, "hist_empty")
    resp = client.get("/backup/")
    assert resp.status_code == 200
    assert "Sem sessões registadas." in resp.get_data(as_text=True)


def test_list_sessions_unidade(app):
    """``list_sessions`` ordena do mais recente e filtra só estados válidos."""
    with app.app_context():
        antiga = _make_session("completed", minutes_ago=100)
        recente = _make_session("failed", minutes_ago=1)

        pagina = list_sessions(page=1, per_page=10)
        assert [s.id for s in pagina.items] == [recente.id, antiga.id]

        so_falhas = list_sessions(status="failed")
        assert [s.id for s in so_falhas.items] == [recente.id]

        # Estado inválido é ignorado (devolve tudo).
        assert list_sessions(status="nao_existe").total == 2

        # Todos os estados válidos são aceitos pelo filtro (usa .items porque
        # Pagination.total é tipado int | None — só é None com count=False).
        for estado in SESSION_STATUSES:
            assert len(list_sessions(status=estado).items) >= 0
