# SPDX-License-Identifier: GPL-2.0-only
"""Testes da importação WiFi do Seestar: cliente JSON-RPC e tarefa em segundo plano."""

import base64
from pathlib import Path
from unittest.mock import patch

import pytest

from app import db
from app.backup.routes import get_seestar_wifi_status, run_seestar_wifi_task
from app.gallery.ingest import SEESTAR_EXTENSIONS
from app.models import GalleryImage, User
from app.seestar_wifi import (
    SecureSession,
    SeestarAuthenticationError,
    SeestarConfigError,
    SeestarConnectionError,
    SeestarWifiClient,
    discover_key_path,
)


def _create_user(username):
    user = User(username=username, email=f"{username}@example.com")
    user.set_password("password123")
    db.session.add(user)
    db.session.commit()
    return user


def _runtime_config(values):
    """Falso ``get_runtime_config`` alimentado por um dicionário fixo."""

    def getter(key, default=None):
        return values.get(key, default)

    return getter


# -- validação do cliente (sem rede) -----------------------------------------


def test_client_rejects_empty_host():
    with pytest.raises(SeestarConfigError):
        SeestarWifiClient("")


def test_client_rejects_invalid_host():
    with pytest.raises(SeestarConfigError):
        SeestarWifiClient("not-an-ip")
    with pytest.raises(SeestarConfigError):
        SeestarWifiClient("192.168.1.1/path")


def test_client_accepts_ipv4():
    client = SeestarWifiClient("192.168.88.142")
    assert client.host == "192.168.88.142"
    assert client.rpc_port == 4700
    assert client.http_port == 80


def test_http_url_quotes_path():
    client = SeestarWifiClient("192.168.88.142")
    url = client.http_url("MyWorks/Album 1/a b.jpg")
    assert url == "http://192.168.88.142:80/MyWorks/Album%201/a%20b.jpg"


def test_discover_key_path_explicit(tmp_path):
    key = tmp_path / "seestar.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
    assert discover_key_path(str(key)) == str(key)


def test_discover_key_path_none_when_absent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SEESTAR_KEY_PATH", raising=False)
    assert discover_key_path(None) is None


def test_list_files_filters_extensions():
    client = SeestarWifiClient("192.168.88.142")
    client.get_albums = lambda: {  # type: ignore[method-assign]
        "path": "MyWorks",
        "list": [{"files": [{"name": "M31"}]}],
    }
    client.get_img_file_page_number = lambda directory, skip_avi=False: 1  # type: ignore[method-assign]
    client.get_img_file_page_name = lambda page=0: [  # type: ignore[method-assign]
        {"name": "ngc7000.jpg", "size_k": 1024},
        {"name": "notes.txt", "size_k": 2},
        {"name": "subdir", "is_dir": True},
    ]
    files = client.list_files(SEESTAR_EXTENSIONS)
    assert files == [
        {
            "remote_path": "MyWorks/M31/ngc7000.jpg",
            "name": "ngc7000.jpg",
            "size_k": 1024,
        }
    ]


# -- cifra rpc1 (SecureSession) -----------------------------------------------


def test_secure_session_wrap_structure():
    secret = bytes(range(48))
    session = SecureSession(secret)
    record = session.wrap('{"id": 1}')
    assert record.startswith("rpc1:")
    raw = base64.b64decode(record[len("rpc1:") :])
    # Os bytes 0-15 do segredo são o id de sessão e seguem no registo.
    assert raw[:16] == secret[:16]
    assert int.from_bytes(raw[16:24], "big") == 1
    # As sequências começam em 1 e aumentam estritamente.
    second = session.wrap('{"id": 2}')
    raw2 = base64.b64decode(second[len("rpc1:") :])
    assert int.from_bytes(raw2[16:24], "big") == 2


def test_secure_session_unwrap_passthrough():
    # Linhas que não são registos rpc1 (JSON simples do firmware) passam
    # através sem alteração.
    session = SecureSession(bytes(range(48)))
    assert session.unwrap('{"id": 1}') == '{"id": 1}'


def test_secure_session_unwrap_rejects_tampered_record():
    secret = bytes(range(48))
    session = SecureSession(secret)
    record = session.wrap('{"id": 1}')
    # Corromper o último byte do ciphertext (mantendo o base64 válido).
    raw = bytearray(base64.b64decode(record[len("rpc1:") :]))
    raw[-1] ^= 0xFF
    tampered = "rpc1:" + base64.b64encode(bytes(raw)).decode("ascii")
    with pytest.raises(SeestarAuthenticationError):
        session.unwrap(tampered)


def test_secure_session_unwrap_rejects_other_session():
    sender = SecureSession(bytes(range(48)))
    other = SecureSession(bytes(range(1, 49)))
    record = sender.wrap('{"id": 1}')
    with pytest.raises(SeestarAuthenticationError):
        other.unwrap(record)


def test_secure_session_rejects_short_secret():
    with pytest.raises(SeestarAuthenticationError):
        SecureSession(bytes(47))


# -- tarefa em segundo plano ---------------------------------------------------


def _wifi_patches(app, tmp_path, config_values, client=None):
    """Contextos de patch comuns à tarefa WiFi (staging dentro de tmp_path)."""
    upload_dir = tmp_path / "gallery"
    upload_dir.mkdir(parents=True, exist_ok=True)
    stack = [
        patch(
            "app.backup.routes.get_runtime_config",
            side_effect=_runtime_config(config_values),
        ),
        patch("app.backup.routes.get_gallery_upload_dir", return_value=upload_dir),
        patch("app.gallery.ingest.get_gallery_upload_dir", return_value=upload_dir),
        patch("app.backup.routes.schedule_auto_solve"),
    ]
    if client is not None:
        stack.append(patch("app.backup.routes.SeestarWifiClient", return_value=client))
    return stack, upload_dir


def test_wifi_task_requires_host(app, tmp_path):
    user = _create_user("wifi_nohost")
    patches, _upload = _wifi_patches(app, tmp_path, {"SEESTAR_HOST": "", "SEESTAR_KEY_PATH": ""})
    with patches[0], patches[1], patches[2], patches[3]:
        run_seestar_wifi_task(app.app_context(), user.id)
    status = get_seestar_wifi_status()
    assert status["status"] == "failed"
    assert "não está configurado" in status["last_result"]


def test_wifi_task_invalid_host_config_error(app, tmp_path):
    user = _create_user("wifi_badhost")
    patches, _upload = _wifi_patches(
        app, tmp_path, {"SEESTAR_HOST": "not-an-ip", "SEESTAR_KEY_PATH": ""}
    )
    with patches[0], patches[1], patches[2], patches[3]:
        run_seestar_wifi_task(app.app_context(), user.id)
    status = get_seestar_wifi_status()
    assert status["status"] == "failed"
    assert "Erro de configuração" in status["last_result"]


def test_wifi_task_all_already_imported(app, tmp_path):
    user = _create_user("wifi_done")
    existing = GalleryImage(
        filename="old.jpg", title="old", filepath="/nao/existe/old.jpg", user_id=user.id
    )
    db.session.add(existing)
    db.session.commit()

    client = type("FakeClient", (), {})()
    client.list_files = lambda extensions=None: [
        {"remote_path": "MyWorks/M31/old.jpg", "name": "old.jpg", "size_k": 100}
    ]
    client.download_file = lambda remote_path, dest_path: (_ for _ in ()).throw(
        AssertionError("não deveria transferir nada")
    )

    patches, _upload = _wifi_patches(
        app,
        tmp_path,
        {"SEESTAR_HOST": "192.168.88.142", "SEESTAR_KEY_PATH": ""},
        client=client,
    )
    with patches[0], patches[1], patches[2], patches[3], patches[4]:
        run_seestar_wifi_task(app.app_context(), user.id)

    status = get_seestar_wifi_status()
    assert status["status"] == "completed"
    assert "já estão importadas" in status["last_result"]


def test_wifi_task_success_imports_missing_only(app, tmp_path):
    user = _create_user("wifi_ok")
    existing = GalleryImage(
        filename="old.jpg", title="old", filepath="/nao/existe/old.jpg", user_id=user.id
    )
    db.session.add(existing)
    db.session.commit()

    client = type("FakeClient", (), {})()
    client.list_files = lambda extensions=None: [
        {"remote_path": "MyWorks/M31/old.jpg", "name": "old.jpg", "size_k": 100},
        {"remote_path": "MyWorks/M31/new.jpg", "name": "new.jpg", "size_k": 200},
    ]

    def fake_download(remote_path, dest_path):
        Path(dest_path).write_bytes(b"novafoto")
        return len(b"novafoto")

    client.download_file = fake_download

    patches, upload_dir = _wifi_patches(
        app,
        tmp_path,
        {"SEESTAR_HOST": "192.168.88.142", "SEESTAR_KEY_PATH": ""},
        client=client,
    )
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3] as mock_solve,
        patches[4],
    ):
        run_seestar_wifi_task(app.app_context(), user.id)

    status = get_seestar_wifi_status()
    assert status["status"] == "completed"
    assert "1 imagens importadas" in status["last_result"]

    image = GalleryImage.query.filter_by(user_id=user.id, filename="new.jpg").one()
    assert (upload_dir / "new.jpg").exists()
    assert (upload_dir / "new.jpg").read_bytes() == b"novafoto"
    assert image.sha256 is not None

    # O plate solve automático é enfileirado apenas para as imagens importadas.
    assert mock_solve.call_count == 1
    assert mock_solve.call_args[0][1] == [image.id]

    # A pasta de staging é removida após a tarefa.
    assert not list(upload_dir.glob("seestar-wifi-*"))


def test_wifi_task_connection_error(app, tmp_path):
    user = _create_user("wifi_conn_err")
    client = type("FakeClient", (), {})()

    def fail_list(extensions=None):
        raise SeestarConnectionError("tempo limite")

    client.list_files = fail_list

    patches, _upload = _wifi_patches(
        app,
        tmp_path,
        {"SEESTAR_HOST": "192.168.88.142", "SEESTAR_KEY_PATH": ""},
        client=client,
    )
    with patches[0], patches[1], patches[2], patches[3], patches[4]:
        run_seestar_wifi_task(app.app_context(), user.id)

    status = get_seestar_wifi_status()
    assert status["status"] == "failed"
    assert "Erro de ligação" in status["last_result"]


def test_wifi_task_authentication_error(app, tmp_path):
    user = _create_user("wifi_auth_err")
    client = type("FakeClient", (), {})()

    def fail_list(extensions=None):
        raise SeestarAuthenticationError("chave inválida")

    client.list_files = fail_list

    patches, _upload = _wifi_patches(
        app,
        tmp_path,
        {"SEESTAR_HOST": "192.168.88.142", "SEESTAR_KEY_PATH": ""},
        client=client,
    )
    with patches[0], patches[1], patches[2], patches[3], patches[4]:
        run_seestar_wifi_task(app.app_context(), user.id)

    status = get_seestar_wifi_status()
    assert status["status"] == "failed"
    assert "autenticação" in status["last_result"]


def test_wifi_task_nothing_transferred(app, tmp_path):
    user = _create_user("wifi_no_transfer")
    client = type("FakeClient", (), {})()
    client.list_files = lambda extensions=None: [
        {"remote_path": "MyWorks/M31/a.jpg", "name": "a.jpg", "size_k": 10}
    ]

    def fail_download(remote_path, dest_path):
        raise SeestarConnectionError("HTTP 404")

    client.download_file = fail_download

    patches, _upload = _wifi_patches(
        app,
        tmp_path,
        {"SEESTAR_HOST": "192.168.88.142", "SEESTAR_KEY_PATH": ""},
        client=client,
    )
    with patches[0], patches[1], patches[2], patches[3], patches[4]:
        run_seestar_wifi_task(app.app_context(), user.id)

    status = get_seestar_wifi_status()
    assert status["status"] == "failed"
    assert "nenhum ficheiro foi transferido" in status["last_result"]
    assert not list(_upload.glob("seestar-wifi-*"))
