# SPDX-License-Identifier: GPL-2.0-only
"""Testes da application factory e da infraestrutura (pragmas, logging, erros)."""

import json
import logging
import sqlite3
import sys
from datetime import UTC, datetime
from typing import cast

import app as app_module
from app import create_app


class _WalFailCursor:
    """Cursor que simula falha ao ativar WAL (bases só de leitura ou sem suporte)."""

    def execute(self, sql, *args):
        if "journal_mode=WAL" in sql:
            raise sqlite3.OperationalError("WAL não suportado neste sistema")

    def close(self):
        pass


class _WalFailConnection(sqlite3.Connection):
    """Ligação sqlite3 real cujos cursores falham no PRAGMA WAL."""

    def cursor(self, *args: object, **kwargs: object) -> sqlite3.Cursor:  # type: ignore[bad-override]
        return cast(sqlite3.Cursor, _WalFailCursor())


def test_pragma_ignora_falha_wal():
    """A conexão não deve rebentar se o PRAGMA WAL falhar (modo de migração)."""
    from app import set_sqlite_pragma

    conn = _WalFailConnection(":memory:")
    set_sqlite_pragma(conn, None)  # não deve levantar exceção


def test_get_config_sem_contexto_devolve_predefinicao():
    """get_config fora de contexto de aplicação devolve o valor por defeito."""
    from app import get_config

    assert get_config("CHAVE_QUALQUER", "predefinicao") == "predefinicao"


def test_filtro_localdt_fora_de_pedido_usa_fuso_predefinido(app):
    """O filtro localdt fora de contexto de pedido recorre ao fuso predefinido."""
    from app import format_local_datetime_filter

    with app.app_context():
        resultado = format_local_datetime_filter(datetime(2026, 12, 25, 22, 30, tzinfo=UTC))
    assert resultado.startswith("2026-12-25")


def test_templates_nao_usam_strftime_direto():
    """Os templates apresentam datas sempre via filtro localdt, nunca strftime.

    As datas na BD são UTC (``utc_now``); ``strftime`` direto mostrava a data
    UTC ao utilizador (ex.: a galeria mostrava o dia errado perto da medianoite
    em fusos com desvio). O filtro ``localdt`` converte para o fuso do
    utilizador ou o predefinido. Corrigido em gallery/index.html a
    25/12/2026; esta guarda impede a regressão.
    """
    from pathlib import Path

    templates_dir = Path(__file__).resolve().parent.parent / "app" / "templates"
    offenders: list[str] = []
    for template in sorted(templates_dir.rglob("*.html")):
        text = template.read_text(encoding="utf-8")
        for n, line in enumerate(text.splitlines(), 1):
            if ".strftime(" in line:
                offenders.append(f"{template.name}:{n}: {line.strip()[:80]}")
    assert not offenders, "Templates com strftime direto (usar o filtro localdt):\n" + "\n".join(
        offenders
    )


def test_templates_th_exigem_scope():
    """Todo <th> dos templates declara scope (acessibilidade).

    Leitores de ecrã usam ``scope`` para associar células aos cabeçalhos.
    Todos os ``<th>`` do projeto são cabeçalhos de coluna (dentro de
    ``<thead>``), pelo que ``scope="col"`` foi acrescentado a 25/12/2026;
    esta guarda impede omissões em tabelas novas.
    """
    import re
    from pathlib import Path

    templates_dir = Path(__file__).resolve().parent.parent / "app" / "templates"
    # <th> seguido de espaço ou ">" (não confunde com <thead>); exclui os
    # que já têm scope=.
    th_tag = re.compile(r"<th(?=[\s>])(?![^>]*\bscope\s*=)", re.IGNORECASE)
    offenders: list[str] = []
    for template in sorted(templates_dir.rglob("*.html")):
        text = template.read_text(encoding="utf-8")
        for match in th_tag.finditer(text):
            line = text[: match.start()].count("\n") + 1
            offenders.append(f"{template.name}:{line}")
    assert not offenders, 'Templates com <th> sem scope (usar scope="col"):\n' + "\n".join(
        offenders
    )


def test_nav_links_tem_aria_current():
    """As ligações da nav do base.html anunciam a página activa (aria-current).

    Leitores de ecrã usam ``aria-current="page"`` para situar o utilizador na
    navegação. Cada ligação com ``url_for`` (excepto ``auth.logout``, que é
    acção e não página) deve ter a condição ``request.endpoint``; adicionado
    a 25/12/2026.
    """
    import re
    from pathlib import Path

    base = (Path(__file__).resolve().parent.parent / "app" / "templates" / "base.html").read_text(
        encoding="utf-8"
    )
    nav = base.split('<ul class="nav-menu"', 1)[-1].split("</nav>", 1)[0]
    offenders = []
    for match in re.finditer(r"<li><a href=\"\{\{ url_for\('([^']+)'\) \}\}\"([^>]*)>", nav):
        endpoint, attrs = match.group(1), match.group(2)
        if endpoint == "auth.logout":
            continue
        if "aria-current" not in attrs:
            offenders.append(endpoint)
    assert not offenders, f"Ligações da nav sem aria-current: {offenders}"


def test_campos_password_tem_autocomplete():
    """Todos os campos type=password declaram autocomplete semântico.

    ``current-password`` (login/alteração) e ``new-password`` (registo/nova
    password) permitem aos gestores de palavras-passe preencher correctamente;
    sem o atributo o browser não sabe que tipo de credencial é. Adicionado
    a 25/12/2026 (login, registo e configurações).
    """
    import re
    from pathlib import Path

    templates_dir = Path(__file__).resolve().parent.parent / "app" / "templates"
    valid_values = {"current-password", "new-password"}
    offenders = []
    for template in sorted(templates_dir.rglob("*.html")):
        text = template.read_text(encoding="utf-8")
        for match in re.finditer(r"<input[^>]*type=[\"']password[\"'][^>]*>", text, re.IGNORECASE):
            tag = match.group(0)
            value = re.search(r"autocomplete=[\"']([^\"']+)[\"']", tag)
            line = text[: match.start()].count("\n") + 1
            if not value or value.group(1) not in valid_values:
                offenders.append(f"{template.name}:{line}")
    assert not offenders, (
        "Campos password sem autocomplete válido (current-password/new-password):\n"
        + "\n".join(offenders)
    )


def test_formatter_estruturado_em_json():
    """O formatador estruturado emite JSON com metadados quando as_json está ativo."""
    from app import _StructuredFormatter

    fmt = _StructuredFormatter()
    fmt.as_json = True
    record = logging.LogRecord(
        "app.teste", logging.WARNING, "teste.py", 10, "mensagem %s", ("teste",), None
    )
    data = json.loads(fmt.format(record))
    assert data["message"] == "mensagem teste"
    assert data["level"] == "WARNING"
    assert data["logger"] == "app.teste"
    assert data["module"] == "teste"
    assert "ts" in data
    assert "exc" not in data


def test_request_id_propagado_e_gerado(client):
    """O header X-Request-ID é reutilizado ou gerado e devolvido na resposta."""
    r1 = client.get("/auth/login", headers={"X-Request-ID": "teste-123"})
    assert r1.headers.get("X-Request-ID") == "teste-123"
    r2 = client.get("/auth/login")
    gerado = r2.headers.get("X-Request-ID") or ""
    assert len(gerado) == 12


def test_formatter_estruturado_inclui_correlation_id():
    """Com correlation_id definido no contexto, o JSON inclui-o no payload."""
    from app import _StructuredFormatter, correlation_id

    fmt = _StructuredFormatter()
    fmt.as_json = True
    token = correlation_id.set("cid-teste")
    try:
        record = logging.LogRecord("app.teste", logging.INFO, "teste.py", 1, "msg", (), None)
        data = json.loads(fmt.format(record))
    finally:
        correlation_id.reset(token)
    assert data["correlation_id"] == "cid-teste"


def test_formatter_estruturado_inclui_auditoria():
    """O payload JSON inclui o objecto ``audit`` quando presente no LogRecord."""
    from app import _StructuredFormatter

    fmt = _StructuredFormatter()
    fmt.as_json = True
    record = logging.LogRecord(
        "astrotools.audit", logging.INFO, "utils.py", 10, "AUDIT teste", (), None
    )
    record.audit = {
        "action": "gallery_delete",
        "actor": "admin",
        "count": 1,
        "reason": "teste",
    }
    data = json.loads(fmt.format(record))
    assert data["audit"]["action"] == "gallery_delete"
    assert data["audit"]["actor"] == "admin"


def test_formatter_estruturado_json_inclui_excecao():
    """Com exc_info definido, o payload JSON inclui o traceback formatado."""
    from app import _StructuredFormatter

    fmt = _StructuredFormatter()
    fmt.as_json = True
    try:
        raise ValueError("falha intencional")
    except ValueError:
        exc_info = sys.exc_info()
    record = logging.LogRecord("app.teste", logging.ERROR, "teste.py", 1, "com erro", (), exc_info)
    data = json.loads(fmt.format(record))
    assert "ValueError" in data["exc"]
    assert "falha intencional" in data["exc"]


def test_configure_logging_aceita_formato_json(app):
    """configure_logging respeita LOG_LEVEL e LOG_FORMAT=json sem erros."""
    from app import configure_logging

    app.config["LOG_FORMAT"] = "json"
    app.config["LOG_LEVEL"] = "DEBUG"
    configure_logging(app)
    assert app.logger.level == logging.DEBUG

    # Repõe o estado por defeito para não afetar testes posteriores.
    app.config["LOG_FORMAT"] = "text"
    app.config["LOG_LEVEL"] = "INFO"
    configure_logging(app)


def test_413_em_api_devolve_json(app):
    """Pedidos acima de MAX_CONTENT_LENGTH em rotas /api devolvem 413 JSON."""
    app.config["MAX_CONTENT_LENGTH"] = 32

    @app.route("/api/teste-upload", methods=["POST"])
    def _api_upload():
        from flask import request

        return {"size": len(request.data)}, 200

    client = app.test_client()
    resp = client.post("/api/teste-upload", data={"campo": "x" * 200})
    assert resp.status_code == 413
    payload = resp.get_json()
    assert payload is not None
    assert payload["code"] == 413
    assert "tamanho máximo" in payload["error"]


def test_500_html_e_json(app):
    """Exceções não tratadas devolvem página 500 (web) ou JSON (API)."""
    # Com TESTING=True o Flask repropagaria a exceção; desativa para
    # exercitar o handler global de 500 tal como em produção.
    app.config["PROPAGATE_EXCEPTIONS"] = False

    @app.route("/falha-web")
    def _falha_web():
        raise RuntimeError("falha intencional na web")

    @app.route("/api/falha")
    def _falha_api():
        raise RuntimeError("falha intencional na API")

    client = app.test_client()
    resp_web = client.get("/falha-web")
    assert resp_web.status_code == 500
    assert "500" in resp_web.get_data(as_text=True)

    resp_api = client.get("/api/falha")
    assert resp_api.status_code == 500
    payload = resp_api.get_json()
    assert payload is not None
    assert payload["code"] == 500


def test_create_app_sem_nome_usa_app_env(monkeypatch):
    """create_app() sem nome lê o ambiente APP_ENV, com fallback development."""
    monkeypatch.setenv("APP_ENV", "testing")
    app = create_app()
    assert app.config["TESTING"] is True

    monkeypatch.delenv("APP_ENV", raising=False)
    app_dev = create_app()
    assert app_dev.config["DEBUG"] is True  # fallback: development


def test_create_app_tolerante_a_falha_na_leitura_de_settings(monkeypatch):
    """Se a leitura de system_settings falhar no arranque, a app é criada na mesma."""

    def _boom(*args, **kwargs):
        raise RuntimeError("BD indisponível")

    monkeypatch.setattr(app_module, "inspect", _boom)
    app = create_app("testing")
    assert app is not None
    assert app.config["TESTING"] is True
