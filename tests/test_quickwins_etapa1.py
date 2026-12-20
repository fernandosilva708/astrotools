# SPDX-License-Identifier: GPL-2.0-only
"""Testes de regressão da Etapa 1: configuração, administrador e Astrometry.net."""

import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import text

from app.astrometry.routes import solve_online
from app.astrometry.services import (
    DEFAULT_ASTROMETRY_URL,
    AstrometryNetPlateSolver,
    AstrometrySettingsService,
    ConnectivityService,
    get_astrometry_base_url,
)
from app.backup.routes import (
    get_seestar_usb_status,
    run_seestar_usb_task,
    sync_and_unmount_seestar,
)
from app.models import User
from seed_db import create_admin_from_env, create_admin_user


def test_admin_not_created_without_credentials(app, monkeypatch):
    """Sem ADMIN_USERNAME/ADMIN_PASSWORD não deve ser criado nenhum utilizador."""
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    with app.app_context():
        assert create_admin_from_env(required=False) is None
        assert User.query.count() == 0


def test_admin_requires_strong_password(app):
    """A criação explícita de administrador rejeita palavras-passe demasiado curtas."""
    with app.app_context():
        with pytest.raises(ValueError, match="pelo menos"):
            create_admin_user("admin", "admin@example.com", "curta")
        assert User.query.count() == 0


def test_admin_created_explicitly_and_password_hashed(app, monkeypatch):
    """Credenciais explícitas criam o administrador e nunca um utilizador xx2 fixo."""
    monkeypatch.setenv("ADMIN_USERNAME", "admin1")
    monkeypatch.setenv("ADMIN_PASSWORD", "PalavraPasseSegura123")
    monkeypatch.setenv("ADMIN_EMAIL", "admin1@example.com")
    with app.app_context():
        user = create_admin_from_env(required=True)
        assert user is not None
        assert user.username == "admin1"
        assert user.email == "admin1@example.com"
        assert user.password_hash != "PalavraPasseSegura123"
        assert user.check_password("PalavraPasseSegura123")
        assert User.query.filter_by(username="xx2").first() is None


def test_admin_update_requires_explicit_flag_and_valid_email(app):
    """Actualizações de administradores exigem --update-admin e validam o email."""
    with app.app_context():
        user, action = create_admin_user("admin", "admin@example.com", "PalavraPasse123")
        assert action == "criado"

        with pytest.raises(ValueError, match="--update-admin"):
            create_admin_user("admin", "outro@example.com", "OutraPalavra123")
        persisted = User.query.get(user.id)
        assert persisted is not None
        assert persisted.email == "admin@example.com"

        updated, action = create_admin_user(
            "admin", "outro@example.com", "OutraPalavra123", allow_update=True
        )
        assert action == "atualizado"
        assert updated.check_password("OutraPalavra123")

        other, _ = create_admin_user("outro", "terceiro@example.com", "TerceiraPalavra123")
        with pytest.raises(ValueError, match="já está associado"):
            create_admin_user("admin", "terceiro@example.com", "OutraPalavra456", allow_update=True)
        with pytest.raises(ValueError, match="já está associado"):
            create_admin_user("novo", "terceiro@example.com", "OutraPalavra789")
        persisted = User.query.get(user.id)
        persisted_other = User.query.get(other.id)
        assert persisted is not None
        assert persisted_other is not None
        assert persisted.email == "outro@example.com"
        assert persisted_other.email == "terceiro@example.com"


def test_astrometry_url_uses_https_and_config(app):
    """O teste de autenticação usa HTTPS e respeita ASTROMETRY_URL configurado."""
    app.config["ASTROMETRY_URL"] = DEFAULT_ASTROMETRY_URL
    assert get_astrometry_base_url(app) == "https://nova.astrometry.net/api"
    app.config["ASTROMETRY_URL"] = "https://exemplo.invalid/api/"
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"status": "success", "session": "sessao-teste"}
    with patch("requests.post", return_value=mock_resp) as mock_post:
        valid, _ = AstrometrySettingsService.test_connection("chave-de-teste")
    assert valid is True
    assert mock_post.call_args.args[0] == "https://exemplo.invalid/api/login"


def test_astrometry_url_normalization_and_http_rejection():
    """Normaliza o URL base e rejeita HTTP em produção."""
    dev_app = SimpleNamespace(
        config={
            "ENVIRONMENT": "development",
            "ASTROMETRY_URL": "https://exemplo.invalid",
        }
    )
    assert get_astrometry_base_url(dev_app) == "https://exemplo.invalid/api"

    dev_app.config["ASTROMETRY_URL"] = "https://exemplo.invalid/proxy/api/"
    assert get_astrometry_base_url(dev_app) == "https://exemplo.invalid/proxy/api"

    dev_app.config["ASTROMETRY_URL"] = "http://exemplo.invalid/api/"
    assert get_astrometry_base_url(dev_app) == "http://exemplo.invalid/api"

    dev_app.config["ASTROMETRY_URL"] = "ftp://exemplo.invalid/api/"
    with pytest.raises(ValueError, match="ASTROMETRY_URL inválido"):
        get_astrometry_base_url(dev_app)

    prod_app = SimpleNamespace(
        config={
            "ENVIRONMENT": "production",
            "ASTROMETRY_URL": "http://exemplo.invalid/api/",
        }
    )
    with pytest.raises(ValueError, match="HTTPS em produção"):
        get_astrometry_base_url(prod_app)


def test_connectivity_uses_configured_astrometry_host(app):
    """O teste de conectividade inclui o host/porta de ASTROMETRY_URL."""
    app.config["ASTROMETRY_URL"] = "https://api.exemplo.invalid:8443/api/"
    hosts = ConnectivityService._target_hosts()
    assert ("api.exemplo.invalid", 8443) in hosts


def test_solve_online_respects_configured_url(app, tmp_path):
    """O fluxo legado solve_online respeita ASTROMETRY_URL no login e no upload."""
    app.config["ASTROMETRY_URL"] = "https://exemplo.invalid/api/"
    image = tmp_path / "img.jpg"
    image.write_bytes(b"fake")
    login_resp = MagicMock()
    login_resp.status_code = 200
    login_resp.json.return_value = {"session": "sessao-teste"}
    upload_resp = MagicMock()
    upload_resp.status_code = 200
    upload_resp.json.return_value = {"subid": 42}
    with patch("requests.post", side_effect=[login_resp, upload_resp]) as mock_post:
        assert solve_online(str(image), "chave-de-teste") == 42
    assert mock_post.call_args_list[0].args[0] == "https://exemplo.invalid/api/login"
    assert mock_post.call_args_list[1].args[0] == "https://exemplo.invalid/api/upload"


def test_plate_solver_respects_configured_url(app, tmp_path):
    """O solucionador remoto usa o URL configurado em vez de um endereço fixo."""
    app.config["ASTROMETRY_URL"] = "https://exemplo.invalid/api/"
    image = tmp_path / "img.jpg"
    image.write_bytes(b"fake")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"status": "error", "errormessage": "sem sessao"}
    with patch("requests.post", return_value=mock_resp) as mock_post:
        res = AstrometryNetPlateSolver.solve(str(image), "chave-de-teste")
    assert res.success is False
    assert mock_post.call_args.args[0] == "https://exemplo.invalid/api/login"


def test_upload_over_limit_returns_413(app):
    """Pedidos acima de MAX_CONTENT_LENGTH devem devolver HTTP 413 sem expor detail técnico."""
    app.config["MAX_CONTENT_LENGTH"] = 32
    client = app.test_client()
    resp = client.post("/auth/login", data={"username": "x" * 100, "password": "y" * 100})
    assert resp.status_code == 413
    assert "tamanho máximo" in resp.get_data(as_text=True)


def _load_init_db_module():
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "init-db.py"
    spec = importlib.util.spec_from_file_location("astrotools_init_db_test", script_path)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_init_db_rejects_missing_and_pending_migrations(app, monkeypatch, capsys):
    """O inicializador recusa bases de dados sem migração ou com revisões pendentes."""
    module = _load_init_db_module()
    monkeypatch.setattr(module, "create_app", lambda: app)

    assert module.init_database() is False
    assert "não foi migrada" in capsys.readouterr().err

    with app.app_context():
        module.db.session.execute(
            text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        )
        module.db.session.execute(
            text("INSERT INTO alembic_version (version_num) VALUES ('revisao-antiga')")
        )
        module.db.session.commit()

    assert module.init_database() is False
    err = capsys.readouterr().err
    assert "revisão mais recente" in err
    assert "flask db upgrade" in err


def test_init_db_accepts_database_at_current_heads(app, monkeypatch):
    """O inicializador aceita uma base de dados que esteja exactamente nos heads."""
    module = _load_init_db_module()
    monkeypatch.setattr(module, "create_app", lambda: app)
    heads = module.ScriptDirectory(str(module.MIGRATIONS_DIR)).get_heads()
    with app.app_context():
        module.db.session.execute(
            text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        )
        for head in heads:
            module.db.session.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:head)"),
                {"head": head},
            )
        module.db.session.commit()
    assert module.init_database() is True


def test_seestar_cleanup_umounts_even_if_sync_times_out():
    """Mesmo com timeout no sync, o ponto de montagem é desmontado."""
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command == ["sync"]:
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 120))
        return SimpleNamespace(returncode=0, stderr=b"")

    with patch("app.backup.routes.subprocess.run", side_effect=fake_run):
        warning = sync_and_unmount_seestar("/mnt/seestar")

    assert warning is not None
    assert "timeout no sync" in warning
    assert calls == [["sync"], ["sudo", "-n", "umount", "/mnt/seestar"]]


def test_seestar_cleanup_reports_sync_failure_and_still_umounts():
    """Uma falha no sync é reportada e não impede a desmontagem."""
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command == ["sync"]:
            return SimpleNamespace(returncode=1, stderr=b"sync: erro")
        return SimpleNamespace(returncode=0, stderr=b"")

    with patch("app.backup.routes.subprocess.run", side_effect=fake_run):
        warning = sync_and_unmount_seestar("/mnt/seestar")

    assert warning is not None
    assert "sync falhou (código 1)" in warning
    assert "sync: erro" in warning
    assert calls[-1] == ["sudo", "-n", "umount", "/mnt/seestar"]


def test_seestar_cleanup_reports_umount_failure():
    """Uma falha no umount é reportada com diagnóstico legível."""

    def fake_run(command, **kwargs):
        if command == ["sync"]:
            return SimpleNamespace(returncode=0, stderr=b"")
        return SimpleNamespace(returncode=32, stderr=b"target is busy")

    with patch("app.backup.routes.subprocess.run", side_effect=fake_run):
        warning = sync_and_unmount_seestar("/mnt/seestar")

    assert warning is not None
    assert "umount falhou" in warning
    assert "target is busy" in warning


def test_run_seestar_task_cleans_mount_on_early_return(app, tmp_path):
    """A limpeza do ponto de montagem é chamada no finally mesmo em retorno antecipado."""
    with (
        patch(
            "app.backup.routes.detect_seestar_usb",
            return_value=(str(tmp_path), True),
        ),
        patch("app.backup.routes.sync_and_unmount_seestar", return_value=None) as mock_cleanup,
    ):
        run_seestar_usb_task(app.app_context(), 1)
    mock_cleanup.assert_called_once_with(str(tmp_path))
    assert get_seestar_usb_status()["running"] is False
