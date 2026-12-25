# SPDX-License-Identifier: GPL-2.0-only
"""Testes da importação WiFi do Seestar: cliente JSON-RPC e tarefa em segundo plano."""

import base64
import json
import socket
from pathlib import Path
from typing import cast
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
    _open_key_envelope,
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


def test_secure_session_unwrap_invalid_base64():
    session = SecureSession(bytes(range(48)))
    with pytest.raises(SeestarAuthenticationError, match="base64"):
        session.unwrap("rpc1:!!!nao-e-base64!!!")


def test_secure_session_unwrap_too_short():
    session = SecureSession(bytes(range(48)))
    curto = "rpc1:" + base64.b64encode(bytes(10)).decode("ascii")
    with pytest.raises(SeestarAuthenticationError, match="curto"):
        session.unwrap(curto)


def test_secure_session_unwrap_rejects_repeated_sequence():
    """Um registo com sequência repetida (não estritamente crescente) é rejeitado."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    secret = bytes(range(48))
    client = SecureSession(secret)
    # Deriva a chave/prefixo s2c como o dispositivo faria e selaria a mensagem.
    okm = HKDF(
        algorithm=hashes.SHA256(),
        length=20,
        salt=secret[:16],
        info=b"seestar-rpc-v1/json/s2c",
    ).derive(secret[16:])
    key, prefix = okm[:16], okm[16:]

    def registo(seq: int) -> str:
        header = secret[:16] + seq.to_bytes(8, "big") + prefix + seq.to_bytes(8, "big")
        sealed = AESGCM(key).encrypt(header[24:], b'{"id": 1}', SecureSession._aad(1, header))
        return "rpc1:" + base64.b64encode(header + sealed).decode("ascii")

    assert client.unwrap(registo(1)) == '{"id": 1}'
    # Repetir o mesmo registo (sequência não estritamente crescente) é rejeitado.
    with pytest.raises(SeestarAuthenticationError, match="repetido"):
        client.unwrap(registo(1))


# -- validação de portos e resolução da chave ---------------------------------


@pytest.mark.parametrize(
    "rpc_port,http_port", [(0, 80), (4700, 0), (-1, 80), (70000, 80), (4700, 99999)]
)
def test_client_rejects_invalid_ports(rpc_port, http_port):
    with pytest.raises(SeestarConfigError, match="Porto"):
        SeestarWifiClient("192.168.88.142", rpc_port=rpc_port, http_port=http_port)


def test_resolve_key_path_prefers_explicit(tmp_path):
    key = tmp_path / "k.pem"
    key.write_text("x", encoding="utf-8")
    client = SeestarWifiClient("192.168.88.142", key_path=str(key))
    assert client._resolve_key_path() == str(key)


def test_resolve_key_path_falls_back_to_discovery(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SEESTAR_KEY_PATH", "")
    client = SeestarWifiClient("192.168.88.142")
    assert client._resolve_key_path() is None


# -- gestão da ligação (socket simulado) --------------------------------------


class _FakeSocket:
    """Socket simulado com respostas pré-programadas para ``recv``."""

    def __init__(self, responses: list[bytes]):
        self._responses = list(responses)
        self.sent: list[bytes] = []
        self.closed = False
        self.timeout: float | None = None

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)

    def recv(self, _n: int) -> bytes:
        if not self._responses:
            return b""
        return self._responses.pop(0)

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def close(self) -> None:
        self.closed = True


def _make_client(monkeypatch, sock: _FakeSocket | None = None, **kwargs):
    """Cria um cliente com ``socket.create_connection`` patcheado."""
    client = SeestarWifiClient("192.168.88.142", **kwargs)
    created: list[_FakeSocket] = []

    def fake_create_connection(addr, timeout=None):
        assert addr == ("192.168.88.142", client.rpc_port)
        assert sock is not None
        created.append(sock)
        return sock

    monkeypatch.setattr("app.seestar_wifi.socket.create_connection", fake_create_connection)
    return client, created


def test_connect_sem_autenticacao_soa_handshake(monkeypatch):
    """Sem chave PEM o handshake é ignorado e a ligação fica autenticada."""
    sock = _FakeSocket([])
    client, _created = _make_client(monkeypatch, sock)
    monkeypatch.setattr("app.seestar_wifi.discover_key_path", lambda explicit=None: None)
    client.connect()
    assert sock.timeout == client.timeout
    assert sock.sent == []
    assert client._authenticated is True


def test_connect_idempotente_quando_ja_autenticado(monkeypatch):
    """Um segundo ``connect`` com sessão autenticada não reabre a ligação."""
    sock = _FakeSocket([])
    client, _created = _make_client(monkeypatch, sock)
    monkeypatch.setattr("app.seestar_wifi.discover_key_path", lambda explicit=None: None)
    client.connect()
    client.connect()
    assert sock.closed is False


def test_connect_falha_tcp_levanta_connection_error(monkeypatch):
    def fail_create(addr, timeout=None):
        raise OSError("ligação recusada")

    monkeypatch.setattr("app.seestar_wifi.socket.create_connection", fail_create)
    client = SeestarWifiClient("192.168.88.142")
    with pytest.raises(SeestarConnectionError, match="Não foi possível ligar"):
        client.connect()


def test_close_sem_socket_e_inofensivo():
    client = SeestarWifiClient("192.168.88.142")
    client.close()  # não deve levantar exceções
    assert client._sock is None
    assert client._authenticated is False


def test_close_tolerante_a_erro_de_fecho(monkeypatch):
    client = SeestarWifiClient("192.168.88.142")

    class _Broken(_FakeSocket):
        def close(self):
            raise OSError("já fechado")

    client._sock = cast(socket.socket, _Broken([]))
    client.close()
    assert client._sock is None


def test_context_managerLiga_eFecha(monkeypatch):
    sock = _FakeSocket([])
    client, _created = _make_client(monkeypatch, sock)
    monkeypatch.setattr("app.seestar_wifi.discover_key_path", lambda explicit=None: None)
    with client as entered:
        assert entered is client
        assert client._authenticated is True
    assert sock.closed is True
    assert client._sock is None


def test_encode_plain_e_cifrada():
    client = SeestarWifiClient("192.168.88.142")
    plain = client._encode({"id": 1})
    assert plain.endswith(b"\r\n")
    assert plain.startswith(b'{"id": 1}')

    client._session = SecureSession(bytes(range(48)))
    cifrado = client._encode({"id": 2})
    assert cifrado.startswith(b"rpc1:")


def test_send_recv_sem_socket_levanta_error():
    client = SeestarWifiClient("192.168.88.142")
    with pytest.raises(SeestarConnectionError, match="Socket não ligado"):
        client._send_recv({"id": 1})


def test_send_recv_falha_envio(monkeypatch):
    sock = _FakeSocket([])
    client, _created = _make_client(monkeypatch, sock)

    def fail_send(data):
        raise OSError("broken pipe")

    sock.sendall = fail_send
    client._sock = cast(socket.socket, sock)
    with pytest.raises(SeestarConnectionError, match="Falha ao enviar"):
        client._send_recv({"id": 1})


def test_send_recv_falha_rececao(monkeypatch):
    sock = _FakeSocket([])
    client, _created = _make_client(monkeypatch, sock)

    def fail_recv(_n):
        raise OSError("reset")

    sock.recv = fail_recv
    client._sock = cast(socket.socket, sock)
    with pytest.raises(SeestarConnectionError, match="Falha ao receber"):
        client._send_recv({"id": 1})


def test_send_recv_ligacao_fechada(monkeypatch):
    sock = _FakeSocket([])  # recv devolve b"" de imediato
    client, _created = _make_client(monkeypatch, sock)
    client._sock = cast(socket.socket, sock)
    with pytest.raises(SeestarConnectionError, match="Ligação fechada"):
        client._send_recv({"id": 1})


def test_send_recv_saltam_quadros_irrelevantes(monkeypatch):
    """Eventos não solicitados, JSON inválido e quadros de outro id são saltados."""
    sock = _FakeSocket(
        [
            b"\r\n",  # linha vazia
            b"{json incompleto\r\n",  # JSON inválido
            b'{"id": 99, "code": 0}\r\n',  # id diferente
            b"[1, 2]\r\n",  # não é dict
            b'{"id": 1, "code": 0, "result": "ok"}\r\n',  # resposta pretendida
        ]
    )
    client, _created = _make_client(monkeypatch, sock)
    client._sock = cast(socket.socket, sock)
    frame = client._send_recv({"id": 1})
    assert frame["result"] == "ok"


def test_send_recv_sem_id_devolve_primeiro_quadro(monkeypatch):
    sock = _FakeSocket([b'{"code": 0, "result": 42}\r\n'])
    client, _created = _make_client(monkeypatch, sock)
    client._sock = cast(socket.socket, sock)
    frame = client._send_recv({"method": "test"})
    assert frame["result"] == 42


def test_send_recv_acumula_fragmentos(monkeypatch):
    """A resposta pode chegar fragmentada em vários ``recv``."""
    sock = _FakeSocket([b'{"id": 1, "re', b'sult": "x"}\r\n'])
    client, _created = _make_client(monkeypatch, sock)
    client._sock = cast(socket.socket, sock)
    assert client._send_recv({"id": 1})["result"] == "x"


# -- handshake RSA e envelope de chave ----------------------------------------


@pytest.fixture(scope="module")
def rsa_key_pair(tmp_path_factory):
    """Par de chaves RSA-2048 partilhado (geração é cara)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path_factory.mktemp("keys") / "seestar.pem"
    path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return key, str(path)


def test_handshake_firmware_antigo_code_103(monkeypatch, rsa_key_pair):
    """Code 103 (método inexistente) trata o firmware como antigo, sem cifra."""
    _priv, key_path = rsa_key_pair
    sock = _FakeSocket([b'{"id": 1001, "code": 103}\r\n'])
    client, _created = _make_client(monkeypatch, sock)
    client._key_path = key_path
    client.connect()
    assert client._authenticated is True
    assert client._session is None
    assert len(sock.sent) == 1


def test_handshake_sem_challenge_valido(monkeypatch, rsa_key_pair):
    """Sem challenge string o handshake assume firmware antigo e termina."""
    _priv, key_path = rsa_key_pair
    sock = _FakeSocket([b'{"id": 1001, "code": 0, "result": null}\r\n'])
    client, _created = _make_client(monkeypatch, sock)
    client._key_path = key_path
    client.connect()
    assert client._session is None
    assert len(sock.sent) == 1


def test_handshake_assina_o_challenge(monkeypatch, rsa_key_pair):
    """Handshake completo: assinatura RSA-SHA1 verificável, sem cifra."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    priv, key_path = rsa_key_pair
    challenge = "abc123"
    sock = _FakeSocket(
        [
            json.dumps({"id": 1001, "code": 0, "result": {"str": challenge}}).encode() + b"\r\n",
            b'{"id": 1002, "code": 0, "result": 0}\r\n',
            b'{"id": 1003, "code": 0}\r\n',
        ]
    )
    client, _created = _make_client(monkeypatch, sock)
    client._key_path = key_path
    client.connect()

    assert client._session is None
    assert len(sock.sent) == 3
    msg = json.loads(sock.sent[1].decode())
    assert msg["method"] == "verify_client"
    assert msg["params"]["data"] == challenge
    signature = base64.b64decode(msg["params"]["sign"])
    priv.public_key().verify(signature, challenge.encode(), padding.PKCS1v15(), hashes.SHA1())


def test_handshake_verify_rejeitado(monkeypatch, rsa_key_pair):
    """Code != 0 em verify_client levanta SeestarAuthenticationError."""
    _priv, key_path = rsa_key_pair
    sock = _FakeSocket(
        [
            b'{"id": 1001, "code": 0, "result": {"str": "c"}}\r\n',
            b'{"id": 1002, "code": 5, "error": "assinatura invalida"}\r\n',
        ]
    )
    client, _created = _make_client(monkeypatch, sock)
    client._key_path = key_path
    with pytest.raises(SeestarAuthenticationError, match="rejeitou o verify_client"):
        client.connect()


def test_handshake_pi_is_verified_nao_fatal(monkeypatch, rsa_key_pair):
    """pi_is_verified com code != 0 é apenas um aviso; a ligação continua."""
    _priv, key_path = rsa_key_pair
    sock = _FakeSocket(
        [
            b'{"id": 1001, "code": 0, "result": {"str": "c"}}\r\n',
            b'{"id": 1002, "code": 0, "result": 0}\r\n',
            b'{"id": 1003, "code": 7}\r\n',
        ]
    )
    client, _created = _make_client(monkeypatch, sock)
    client._key_path = key_path
    client.connect()
    assert client._authenticated is True


def test_handshake_rpc1_active_session(monkeypatch, tmp_path, rsa_key_pair):
    """Com msg_fmt=rpc1 a sessão cifrada negocia e pi_is_verified sai selado."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    from app.seestar_wifi import _ENVELOPE_LABEL

    priv, key_path = rsa_key_pair
    challenge = "xyz789"
    secret = bytes(range(48))
    envelope_data = base64.b64encode(
        priv.public_key().encrypt(
            secret,
            padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=_ENVELOPE_LABEL + challenge.encode("utf-8"),
            ),
        )
    ).decode("ascii")
    envelope = {
        "version": 1,
        "wrap": "RSA-OAEP-SHA256",
        "kdf": "HKDF-SHA256",
        "cipher": "AES-128-GCM",
        "msg_fmt": "rpc1",
        "data": envelope_data,
    }
    sock = _FakeSocket(
        [
            json.dumps({"id": 1001, "code": 0, "result": {"str": challenge}}).encode() + b"\r\n",
            json.dumps({"id": 1002, "code": 0, "result": {"key_envelope": envelope}}).encode()
            + b"\r\n",
            b'{"id": 1003, "code": 0}\r\n',  # resposta em claro (unwrap passa através)
        ]
    )
    client, _created = _make_client(monkeypatch, sock)
    client._key_path = key_path
    client.connect()

    assert client._session is not None
    # A terceira mensagem (pi_is_verified) viaja cifrada como registo rpc1.
    assert sock.sent[2].startswith(b"rpc1:")


def test_session_from_verify_variantes():
    """Apenas msg_fmt=rpc1 cria sessão; outros formatos são ignorados/rejeitados."""
    fn = SeestarWifiClient._session_from_verify
    assert fn({"result": 0}, "k", "c") is None
    assert fn({"result": {"key_envelope": "texto"}}, "k", "c") is None
    assert fn({"result": {"key_envelope": {"msg_fmt": "none"}}}, "k", "c") is None
    assert fn({"result": {"key_envelope": {"msg_fmt": "enc1"}}}, "k", "c") is None
    with pytest.raises(SeestarAuthenticationError, match="não suportado"):
        fn({"result": {"key_envelope": {"msg_fmt": "rpc2"}}}, "k", "c")


def test_open_key_envelope_campo_invalido():
    with pytest.raises(SeestarAuthenticationError, match="Envelope de chave"):
        _open_key_envelope("k.pem", {"version": 2}, "c")


def test_open_key_envelope_rejeita_chave_nao_rsa(tmp_path, rsa_key_pair):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    ec_key = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / "ec.pem"
    path.write_bytes(
        ec_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    envelope = {
        "version": 1,
        "wrap": "RSA-OAEP-SHA256",
        "kdf": "HKDF-SHA256",
        "cipher": "AES-128-GCM",
        "data": "",
    }
    with pytest.raises(SeestarAuthenticationError, match="RSA"):
        _open_key_envelope(str(path), envelope, "c")


def test_open_key_envelope_dados_invalidos(tmp_path, rsa_key_pair):
    """Data não é base64 válido → erro envolto com mensagem de desempacotamento."""
    _priv, key_path = rsa_key_pair
    envelope = {
        "version": 1,
        "wrap": "RSA-OAEP-SHA256",
        "kdf": "HKDF-SHA256",
        "cipher": "AES-128-GCM",
        "data": "!!!nao-e-base64!!!",
    }
    with pytest.raises(SeestarAuthenticationError, match="desempacotar"):
        _open_key_envelope(key_path, envelope, "c")


def test_open_key_envelope_secret_comprimento_errado(tmp_path, rsa_key_pair):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    from app.seestar_wifi import _ENVELOPE_LABEL

    priv, key_path = rsa_key_pair
    envelope_data = base64.b64encode(
        priv.public_key().encrypt(
            bytes(47),  # comprimento errado
            padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=_ENVELOPE_LABEL + b"c",
            ),
        )
    ).decode("ascii")
    envelope = {
        "version": 1,
        "wrap": "RSA-OAEP-SHA256",
        "kdf": "HKDF-SHA256",
        "cipher": "AES-128-GCM",
        "data": envelope_data,
    }
    with pytest.raises(SeestarAuthenticationError, match="esperados 48"):
        _open_key_envelope(key_path, envelope, "c")


def test_sign_challenge_rejeita_chave_nao_rsa(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    ec_key = ec.generate_private_key(ec.SECP256R1())
    path = tmp_path / "ec2.pem"
    path.write_bytes(
        ec_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    with pytest.raises(SeestarAuthenticationError, match="RSA"):
        SeestarWifiClient._sign_challenge(str(path), "challenge")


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


# -- chamadas JSON-RPC de dados -----------------------------------------------


def _connected_client(monkeypatch, responses: list[bytes], **kwargs):
    """Cliente pré-ligado (sem chave) com respostas pré-programadas."""
    sock = _FakeSocket(responses)
    client, _created = _make_client(monkeypatch, sock, **kwargs)
    monkeypatch.setattr("app.seestar_wifi.discover_key_path", lambda explicit=None: None)
    client.connect()
    return client, sock


def test_call_envia_metodo_e_devolve_result(monkeypatch):
    client, sock = _connected_client(
        monkeypatch, [b'{"id": 1, "code": 0, "result": {"path": "MyWorks"}}\r\n']
    )
    result = client.call("get_albums")
    assert result == {"path": "MyWorks"}
    sent = json.loads(sock.sent[0].decode())
    assert sent["method"] == "get_albums"
    assert sent["verify"] is True
    assert "params" not in sent


def test_call_com_params_inclui_params(monkeypatch):
    client, sock = _connected_client(monkeypatch, [b'{"id": 1, "code": 0, "result": 3}\r\n'])
    assert client.call("get_img_file_page_number", {"dir": "MyWorks/M31"}) == 3
    sent = json.loads(sock.sent[0].decode())
    assert sent["params"] == {"dir": "MyWorks/M31"}


def test_call_codigo_de_erro_levanta_connection_error(monkeypatch):
    client, _sock = _connected_client(
        monkeypatch, [b'{"id": 1, "code": 5, "error": "album inexistente"}\r\n']
    )
    with pytest.raises(SeestarConnectionError, match="código 5"):
        client.call("get_albums")


def test_call_sem_code_e_sucesso(monkeypatch):
    """Respostas sem campo code (None) são tratadas como sucesso."""
    client, _sock = _connected_client(monkeypatch, [b'{"id": 1, "result": 7}\r\n'])
    assert client.call("ping") == 7


def test_metodos_de_listagem_enviam_os_comandos_certos(monkeypatch):
    client, sock = _connected_client(
        monkeypatch,
        [
            b'{"id": 1, "code": 0, "result": {"path": "MyWorks", "list": []}}\r\n',
            b'{"id": 2, "code": 0, "result": 2}\r\n',
            b'{"id": 3, "code": 0, "result": []}\r\n',
        ],
    )
    assert client.get_albums() == {"path": "MyWorks", "list": []}
    assert client.get_img_file_page_number("MyWorks/M31", skip_avi=True) == 2
    assert client.get_img_file_page_name(page=1) == []
    methods = [json.loads(c.decode())["method"] for c in sock.sent]
    assert methods == ["get_albums", "get_img_file_page_number", "get_img_file_page_name"]


# -- normalização do nº de páginas --------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        (3, 3),
        ("5", 5),
        ({"count": 2}, 2),
        ({"pages": 4}, 4),
        ({"page_count": 6}, 6),
        ({"total": 8}, 8),
        ({"outro": 1}, 0),  # chave desconhecida → int(dict) falha → 0
        (None, 0),
        ("banana", 0),
        (-3, 0),  # máximos com 0
    ],
)
def test_as_page_count(value, expected):
    assert SeestarWifiClient._as_page_count(value) == expected


# -- list_files: variantes de resposta ----------------------------------------


def test_list_files_albums_como_lista_pura():
    client = SeestarWifiClient("192.168.88.142")
    client.get_albums = lambda: [{"files": [{"name": "M31"}]}]  # type: ignore[method-assign]
    client.get_img_file_page_number = lambda directory, skip_avi=False: 1  # type: ignore[method-assign]
    client.get_img_file_page_name = lambda page=0: [  # type: ignore[method-assign]
        {"name": "a.fits", "size_k": 1}
    ]
    files = client.list_files()
    assert files == [{"remote_path": "MyWorks/M31/a.fits", "name": "a.fits", "size_k": 1}]


def test_list_files_root_personalizado():
    client = SeestarWifiClient("192.168.88.142")
    client.get_albums = lambda: {"path": "Disco1", "list": [{"files": [{"name": "M42"}]}]}  # type: ignore[method-assign]
    client.get_img_file_page_number = lambda directory, skip_avi=False: 1  # type: ignore[method-assign]
    client.get_img_file_page_name = lambda page=0: [  # type: ignore[method-assign]
        {"name": "b.jpg"}
    ]
    files = client.list_files()
    assert files[0]["remote_path"] == "Disco1/M42/b.jpg"


def test_list_files_ignora_entracoes_invalidas():
    client = SeestarWifiClient("192.168.88.142")
    client.get_albums = lambda: {  # type: ignore[method-assign]
        "list": [
            "texto",  # grupo não-dict
            {"files": ["album-invalido"]},  # álbum não-dict
            {"files": [{"sem_name": 1}]},  # álbum sem nome
            {"files": [{"name": "M31"}]},  # único álbum válido
        ]
    }
    client.get_img_file_page_number = lambda directory, skip_avi=False: 1  # type: ignore[method-assign]
    client.get_img_file_page_name = lambda page=0: [  # type: ignore[method-assign]
        "entrada",  # não-dict
        {"is_dir": True, "name": "sub"},  # directório
        {"name": ""},  # sem nome
        {"name": "ok.jpg"},
    ]
    assert client.list_files() == [
        {"remote_path": "MyWorks/M31/ok.jpg", "name": "ok.jpg", "size_k": None}
    ]


def test_list_files_album_inacessivel_continua():
    client = SeestarWifiClient("192.168.88.142")
    client.get_albums = lambda: {  # type: ignore[method-assign]
        "list": [
            {"files": [{"name": "ruim"}]},
            {"files": [{"name": "bom"}]},
        ]
    }

    def page_number(directory, skip_avi=False):
        if directory.endswith("ruim"):
            raise SeestarConnectionError("timeout")
        return 1

    client.get_img_file_page_number = page_number  # type: ignore[method-assign]
    client.get_img_file_page_name = lambda page=0: [  # type: ignore[method-assign]
        {"name": "c.jpg"}
    ]
    files = client.list_files()
    assert [f["name"] for f in files] == ["c.jpg"]


def test_list_files_pagina_com_erro_para_o_album():
    client = SeestarWifiClient("192.168.88.142")
    client.get_albums = lambda: {"list": [{"files": [{"name": "M31"}]}]}  # type: ignore[method-assign]
    client.get_img_file_page_number = lambda directory, skip_avi=False: 2  # type: ignore[method-assign]

    def page_name(page=0):
        if page == 0:
            return [{"name": "a.jpg"}]
        raise SeestarConnectionError("ligação caiu")

    client.get_img_file_page_name = page_name  # type: ignore[method-assign]
    files = client.list_files()
    assert [f["name"] for f in files] == ["a.jpg"]


def test_list_files_pagina_nao_lista_e_ignorada():
    client = SeestarWifiClient("192.168.88.142")
    client.get_albums = lambda: {"list": [{"files": [{"name": "M31"}]}]}  # type: ignore[method-assign]
    client.get_img_file_page_number = lambda directory, skip_avi=False: 1  # type: ignore[method-assign]
    client.get_img_file_page_name = lambda page=0: {"erro": "formato inesperado"}  # type: ignore[method-assign]
    assert client.list_files() == []


# -- download HTTP -------------------------------------------------------------


def test_download_file_streaming_e_escrita(tmp_path):
    import requests as requests_lib

    client = SeestarWifiClient("192.168.88.142")
    chunks = [b"abc", b"", b"def"]  # chunk vazio é ignorado

    class _FakeResponse:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def iter_content(self, chunk_size):
            return iter(chunks)

    with patch.object(requests_lib, "get", return_value=_FakeResponse()):
        dest = tmp_path / "sub" / "foto.fits"
        written = client.download_file("MyWorks/M31/foto.fits", dest)
    assert written == 6
    assert dest.read_bytes() == b"abcdef"


def test_download_file_http_erro(tmp_path):
    import requests as requests_lib

    client = SeestarWifiClient("192.168.88.142")

    class _FakeResponse:
        status_code = 404

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    with patch.object(requests_lib, "get", return_value=_FakeResponse()):
        with pytest.raises(SeestarConnectionError, match="HTTP 404"):
            client.download_file("MyWorks/M31/sumido.jpg", tmp_path / "x.jpg")


def test_download_file_falha_de_rede(tmp_path):
    import requests as requests_lib

    client = SeestarWifiClient("192.168.88.142")
    with patch.object(
        requests_lib, "get", side_effect=requests_lib.ConnectionError("ligação recusada")
    ):
        with pytest.raises(SeestarConnectionError, match="Falha de rede"):
            client.download_file("MyWorks/M31/a.jpg", tmp_path / "a.jpg")
