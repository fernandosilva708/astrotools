# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos utilitários gerais de ``app/utils.py``.

Cobre a validação de caminhos (directório e texto), a resolução dinâmica do
directório de uploads, o mínimo de espaço em disco, o pedido HTTP seguro
(``safe_get``), a raiz do projecto e o fallback de localização.
"""

from unittest.mock import patch

import pytest
import requests

from app import db
from app.models import Location, User
from app.utils import (
    LocationService,
    flash_i18n,
    get_gallery_upload_dir,
    get_min_free_gb,
    get_project_root,
    resolve_project_path,
    safe_get,
    validate_directory_setting,
    validate_path_text,
)

# -- get_project_root / resolve_project_path --------------------------------------


def test_get_project_root_e_resolve_project_path():
    """A raiz do projecto existe e caminhos relativos são resolvidos a partir dela."""
    root = get_project_root()
    assert (root / "app").is_dir()
    relativo = resolve_project_path("instance/teste.db")
    assert relativo.is_absolute()
    assert relativo == root / "instance" / "teste.db"


# -- validate_directory_setting ---------------------------------------------------


def test_validate_directory_setting_vazio_devolve_string_vazia(tmp_path):
    """Um valor None/vazio é aceite como string vazia."""
    assert validate_directory_setting(None, "pasta") == ""
    assert validate_directory_setting("   ", "pasta") == ""


def test_validate_directory_setting_caracteres_invalidos_rejeitados(tmp_path):
    """Caracteres de controlo (NUL, nova linha) são rejeitados."""
    with pytest.raises(ValueError, match="caracteres inválidos"):
        validate_directory_setting("pasta\nmau", "pasta")
    with pytest.raises(ValueError, match="caracteres inválidos"):
        validate_directory_setting("pasta\x00", "pasta")


def test_validate_directory_setting_traversal_rejeitado(tmp_path):
    """Segmentos '..' são rejeitados."""
    with pytest.raises(ValueError, match="'\\.\\.'"):
        validate_directory_setting("../secrets", "pasta")


def test_validate_directory_setting_inexistente_rejeitado(tmp_path):
    """Um directório que não existe é rejeitado."""
    with pytest.raises(ValueError, match="não existe"):
        validate_directory_setting(str(tmp_path / "ausente"), "pasta")


def test_validate_directory_setting_ficheiro_rejeitado(tmp_path):
    """Um caminho que não é directório é rejeitado."""
    ficheiro = tmp_path / "ficheiro.txt"
    ficheiro.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="directório"):
        validate_directory_setting(str(ficheiro), "pasta")


def test_validate_directory_setting_nao_gravavel_rejeitado(tmp_path):
    """Com ``writable=True`` um directório sem escrita é rejeitado."""
    pasta = tmp_path / "somente_leitura"
    pasta.mkdir()
    with patch("os.access", return_value=False):
        with pytest.raises(ValueError, match="gravável"):
            validate_directory_setting(str(pasta), "pasta", writable=True)


def test_validate_directory_setting_valido(tmp_path):
    """Um directório existente e gravável é devolvido normalizado."""
    pasta = tmp_path / "valida"
    pasta.mkdir()
    resultado = validate_directory_setting(str(pasta), "pasta")
    assert resultado == str(pasta.resolve())


# -- validate_path_text -------------------------------------------------------------


def test_validate_path_text_vazio_devolve_string_vazia():
    """Um valor None/vazio é aceite como string vazia."""
    assert validate_path_text(None, "caminho") == ""
    assert validate_path_text("  ", "caminho") == ""


def test_validate_path_text_caracteres_invalidos_rejeitados():
    """Caracteres de controlo são rejeitados mesmo sem exigir existência."""
    with pytest.raises(ValueError, match="caracteres inválidos"):
        validate_path_text("caminho\rruim", "caminho")


def test_validate_path_text_traversal_rejeitado():
    """Segmentos '..' são rejeitados."""
    with pytest.raises(ValueError, match="'\\.\\.'"):
        validate_path_text("a/../b", "caminho")


def test_validate_path_text_valido_nao_exige_existencia():
    """Um caminho inexistente mas sintacticamente válido é aceite."""
    assert validate_path_text("pasta/nova", "caminho") == "pasta/nova"


# -- get_gallery_upload_dir -----------------------------------------------------------


def test_get_gallery_upload_dir_sem_configuracao_usa_predefinicao(app, tmp_path):
    """Sem configuração na BD nem no app.config, usa 'uploads/gallery'."""
    with app.app_context():
        # Garante que não há configuração runtime para esta chave.
        from app.models import SystemSetting

        db.session.query(SystemSetting).filter_by(key="GALLERY_UPLOAD_FOLDER").delete()
        db.session.commit()
        app.config.pop("GALLERY_UPLOAD_FOLDER", None)
        caminho = get_gallery_upload_dir()
        assert caminho.name == "gallery"
        assert caminho.is_dir()


def test_get_gallery_upload_dir_caracteres_invalidos_rejeitados(app):
    """Uma configuração com caracteres de controlo rebenta com ValueError."""
    with app.app_context():
        with patch("app.get_runtime_config", return_value="pasta\ninvalida"):
            with pytest.raises(ValueError, match="caracteres inválidos"):
                get_gallery_upload_dir()


def test_get_gallery_upload_dir_traversal_rejeitado(app):
    """Uma configuração com '..' rebenta com ValueError."""
    with app.app_context():
        with patch("app.get_runtime_config", return_value="../escape"):
            with pytest.raises(ValueError, match="'\\.\\.'"):
                get_gallery_upload_dir()


def test_get_gallery_upload_dir_sem_contexto_de_app():
    """Fora de contexto de aplicação usa o valor predefinido."""
    caminho = get_gallery_upload_dir()
    assert caminho.name == "gallery"
    assert caminho.is_dir()


# -- get_min_free_gb --------------------------------------------------------------------


def test_get_min_free_gb_sem_contexto_usa_env(monkeypatch):
    """Fora de contexto de aplicação, o mínimo vem da variável de ambiente."""
    monkeypatch.setenv("BACKUP_MIN_FREE_GB", "7.5")
    assert get_min_free_gb() == 7.5


def test_get_min_free_gb_com_contexto_usa_app_config(app):
    """Dentro de contexto de aplicação, o mínimo vem do app.config."""
    with app.app_context():
        from flask import current_app

        current_app.config["BACKUP_MIN_FREE_GB"] = 3.0
        assert get_min_free_gb() == 3.0


# -- safe_get -------------------------------------------------------------------------


def test_safe_get_url_nao_permitida_e_bloqueada():
    """Um alvo interno/loopback levanta exceção sem contactar a rede."""
    with pytest.raises(Exception, match="não permitida"):
        safe_get("http://127.0.0.1/secreto")


def test_safe_get_erro_de_ligacao_generico(monkeypatch):
    """Um erro de ligação inesperado é normalizado em 'Erro de ligação'."""

    monkeypatch.setattr("app.utils._is_safe_url", lambda url: True)

    def _falha(*args, **kwargs):
        raise requests.exceptions.ConnectionError("ligação recusada")

    monkeypatch.setattr("app.utils.http.get", _falha)
    with pytest.raises(Exception, match="Erro de ligação ao serviço."):
        safe_get("https://example.com/api")


def test_safe_get_sucesso(monkeypatch):
    """Um pedido 200 devolve a resposta."""
    monkeypatch.setattr("app.utils._is_safe_url", lambda url: True)

    class _FakeResponse:
        def raise_for_status(self):
            return None

    monkeypatch.setattr("app.utils.http.get", lambda *a, **k: _FakeResponse())
    resposta = safe_get("https://example.com/api")
    assert resposta.raise_for_status is not None


def test_safe_get_timeout_e_normalizado(monkeypatch):
    """Um Timeout do requests é normalizado em mensagem amigável."""
    monkeypatch.setattr("app.utils._is_safe_url", lambda url: True)

    def _timeout(*args, **kwargs):
        raise requests.exceptions.Timeout("demorou demasiado")

    monkeypatch.setattr("app.utils.http.get", _timeout)
    with pytest.raises(Exception, match="demorou demasiado tempo"):
        safe_get("https://example.com/api")


def test_safe_get_http_error_com_resposta(monkeypatch):
    """Um HTTPError com resposta reporta o código de estado."""
    monkeypatch.setattr("app.utils._is_safe_url", lambda url: True)

    class _FakeResponse:
        status_code = 503

    def _http_error(*args, **kwargs):
        raise requests.exceptions.HTTPError(response=_FakeResponse())

    monkeypatch.setattr("app.utils.http.get", _http_error)
    with pytest.raises(Exception, match="503"):
        safe_get("https://example.com/api")


def test_safe_get_http_error_sem_resposta(monkeypatch):
    """Um HTTPError sem resposta reporta estado 'desconhecido'."""
    monkeypatch.setattr("app.utils._is_safe_url", lambda url: True)

    def _http_error(*args, **kwargs):
        raise requests.exceptions.HTTPError()

    monkeypatch.setattr("app.utils.http.get", _http_error)
    with pytest.raises(Exception, match="desconhecido"):
        safe_get("https://example.com/api")


# -- LocationService --------------------------------------------------------------------


def test_location_service_fallback_sem_contexto():
    """Fora de contexto de pedido, devolve o fallback de Lisboa."""
    local = LocationService.get_current_location()
    assert local.name == "Lisboa (Default)"
    assert local.latitude == pytest.approx(38.7223)


def test_location_service_utilizador_autenticado_com_local(app):
    """Com pedido e utilizador autenticado, usa o local predefinido do utilizador."""
    with app.test_request_context("/"):
        user = User(username="local_user", email="local@example.com")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
        local = Location(name="Serra", latitude=38.7, longitude=-9.1, user_id=user.id)
        db.session.add(local)
        db.session.commit()
        user.default_location_id = local.id
        db.session.commit()

        from flask_login import login_user

        login_user(user)
        actual = LocationService.get_current_location()
        assert actual.name == "Serra"


# -- flash_i18n ----------------------------------------------------------------------


def test_flash_i18n_interpola_fallback_com_variaveis(app):
    """A fallback PT é interpolada com as variáveis (marcadores {nome})."""
    with app.test_request_context("/"):
        flash_i18n("chave_teste", "Alvo {nome} criado.", nome="M31")
        from flask import session

        payload = session["_flashes"][-1][1]
        assert payload["key"] == "chave_teste"
        assert payload["fallback"] == "Alvo M31 criado."
        assert payload["vars"] == {"nome": "M31"}


def test_flash_i18n_fallback_com_chaves_literais_mantem_se_sem_interpolar(app):
    """Fallback com chaves de dicionário literais (ex.: JSON) não rebenta:
    o ``str.format`` levanta KeyError e a fallback é apresentada tal qual."""
    with app.test_request_context("/"):
        flash_i18n("chave_teste", "Valor inválido: {'campo': 'x'}", campo="y")
        from flask import session

        payload = session["_flashes"][-1][1]
        assert payload["fallback"] == "Valor inválido: {'campo': 'x'}"


def test_audit_action_emite_campos_estruturados():
    """Acções destrutivas registam actor, contagem e motivo em log estruturado."""
    from unittest.mock import patch

    from app.utils import audit_action, audit_logger

    with patch.object(audit_logger, "info") as mock_info:
        audit_action("gallery_delete", actor="admin", count=2, reason="limpeza")
    mock_info.assert_called_once()
    extra = mock_info.call_args.kwargs["extra"]["audit"]
    assert extra["action"] == "gallery_delete"
    assert extra["actor"] == "admin"
    assert extra["count"] == 2
    assert extra["reason"] == "limpeza"
