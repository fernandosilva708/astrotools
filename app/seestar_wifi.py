# SPDX-License-Identifier: GPL-2.0-only
"""Cliente de importação WiFi do Seestar S50 (JSON-RPC 4700 + HTTP 80).

Implementa o protocolo de engenharia reversa documentado pelos projetos
``seestarpy``/``seestar_alp`` para listar álbuns e ficheiros do telescópio e
descarregá-los através do servidor HTTP embutido, sem depender de bibliotecas
específicas do Seestar (apenas ``cryptography`` e ``requests``, já presentes).

Fluxo de protocolo (porta 4700, JSON-RPC terminado em CRLF):

1. **Handshake RSA** (firmware 7.18+): o telescópio envia um *challenge*
   (``get_verify_str``); o cliente assina-o com RSA-SHA1/PKCS#1 v1.5 usando a
   chave privada PEM e responde em ``verify_client``. A chave privada é a mesma
   para todos os dispositivos (embutida no APK Android da ZWO).
2. **Cifragem de mensagens** (firmware 10.03+): se ``verify_client`` devolver um
   ``key_envelope`` com ``msg_fmt == "rpc1"``, todas as mensagens seguintes são
   seladas/descifradas como registos ``rpc1:`` (AES-128-GCM, envelope
   RSA-OAEP-SHA256, KDF HKDF-SHA256, sequências a partir de 1).
3. **Listagem**: ``get_albums`` devolve os grupos/álbuns; para cada álbum,
   ``get_img_file_page_number`` define o contexto e devolve o nº de páginas e
   ``get_img_file_page_name`` pagina os ficheiros (20 por página).
4. **Download**: o servidor HTTP embutido (porta 80) serve os ficheiros em
   ``http://<ip>/<caminho>``, sem autenticação.

A chave privada PEM é fornecida pelo utilizador via ``SEESTAR_KEY_PATH`` (nunca
é criada nem armazenada pela aplicação). Descoberta: ``SEESTAR_KEY_PATH`` →
``seestar.pem`` (cwd) → ``~/.seestarpy/seestar.pem``. Sem chave, assume-se
firmware antigo (sem autenticação) e a ligação falhará de forma explícita se o
telescópio exigir handshake.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import logging
import os
import socket
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

# Portas do protocolo Seestar
RPC_PORT = 4700  # JSON-RPC (handshake + listagem)
HTTP_PORT = 80  # servidor HTTP embutido (download de ficheiros)

# Identificadores reservados do handshake (espelham o seestarpy)
_ID_GET_VERIFY = 1001
_ID_VERIFY = 1002
_ID_PI_VERIFIED = 1003

# Constantes do registo cifrado "rpc1" (firmware 10.03+)
_RECORD_PREFIX = "rpc1:"
_ENVELOPE_LABEL = b"seestar-rpc-envelope-v1:"  # + o challenge assinado
_AAD_PREFIX = b"seestar-field-v1"
# Contexto "json" mais três cadeias vazias, cada uma como comprimento 2 bytes + bytes
_AAD_CONTEXT = b"".join(len(s).to_bytes(2, "big") + s for s in (b"json", b"", b"", b""))
_HEADER_LEN = 36  # id de sessão (16) + seq (8) + prefixo nonce (4) + seq (8)
_TAG_LEN = 16
_TO_DEVICE, _FROM_DEVICE = 0, 1
_ENVELOPE_FIELDS = {
    "version": 1,
    "wrap": "RSA-OAEP-SHA256",
    "kdf": "HKDF-SHA256",
    "cipher": "AES-128-GCM",
}


class SeestarConfigError(ValueError):
    """Configuração em falta ou inválida (host, portos, chave PEM)."""


class SeestarAuthenticationError(Exception):
    """O telescópio rejeitou a assinatura do cliente ou o envelope de chave."""


class SeestarConnectionError(ConnectionError):
    """Não foi possível ligar ao telescópio ou comunicar com ele."""


def _derive_direction(salt: bytes, ikm: bytes, direction: str) -> tuple[bytes, bytes]:
    """HKDF-SHA256 → (chave AES de 16 bytes, prefixo de nonce de 4 bytes)."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    okm = HKDF(
        algorithm=hashes.SHA256(),
        length=20,
        salt=salt,
        info=f"seestar-rpc-v1/json/{direction}".encode(),
    ).derive(ikm)
    return okm[:16], okm[16:]


class SecureSession:
    """Cifragem de mensagem inteira num socket autenticado (firmware 10.03+).

    Construída a partir do segredo de 48 bytes do envelope ``verify_client``:
    os bytes 0-15 são o id de sessão e o salt do HKDF, os bytes 16-47 o
    material da chave. Cada direção tem a sua própria chave AES-128-GCM e
    prefixo de nonce.

    Um registo é ``rpc1:`` + base64(id de sessão, sequência big-endian de 8
    bytes, prefixo do nonce, a sequência de novo, ciphertext, tag). As
    sequências começam em 1 e têm de aumentar estritamente, pelo que os envios
    numa sessão têm de ser serializados pelo chamador.
    """

    def __init__(self, secret: bytes):
        if len(secret) != 48:
            raise SeestarAuthenticationError(
                f"O segredo da sessão tem de ter 48 bytes, recebidos {len(secret)}"
            )
        salt, ikm = secret[:16], secret[16:]
        self.session_id = salt
        self._send_key, self._send_prefix = _derive_direction(salt, ikm, "c2s")
        self._recv_key, _ = _derive_direction(salt, ikm, "s2c")
        self._send_seq = 0
        self._recv_seq = 0

    @staticmethod
    def _aad(direction: int, header: bytes) -> bytes:
        return _AAD_PREFIX + bytes([direction]) + header + _AAD_CONTEXT

    def wrap(self, text: str) -> str:
        """Sela uma mensagem JSON (sem fim de linha) como registo ``rpc1:``."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        self._send_seq += 1
        seq = self._send_seq.to_bytes(8, "big")
        header = self.session_id + seq + self._send_prefix + seq
        sealed = AESGCM(self._send_key).encrypt(
            header[24:], text.encode("utf-8"), self._aad(_TO_DEVICE, header)
        )
        return _RECORD_PREFIX + base64.b64encode(header + sealed).decode("ascii")

    def unwrap(self, line: str) -> str:
        """Abre um registo ``rpc1:``; qualquer outra linha é devolvida inalterada.

        O firmware responde a um pedido simples (``test_connection``, por
        exemplo) em JSON simples mesmo num socket cifrado, por isso ambos os
        tipos de linha são normalizados aqui.
        """
        if not line.startswith(_RECORD_PREFIX):
            return line
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        try:
            raw = base64.b64decode(line[len(_RECORD_PREFIX) :], validate=True)
        except ValueError as exc:
            raise SeestarAuthenticationError(f"Registo rpc1 não é base64 válido: {exc}")
        if len(raw) < _HEADER_LEN + _TAG_LEN:
            raise SeestarAuthenticationError("Registo rpc1 demasiado curto")
        header, sealed = raw[:_HEADER_LEN], raw[_HEADER_LEN:]
        if header[:16] != self.session_id:
            raise SeestarAuthenticationError("Registo rpc1 pertence a outra sessão")
        seq = int.from_bytes(header[16:24], "big")
        if seq <= self._recv_seq:
            raise SeestarAuthenticationError(f"Registo rpc1 repetido ou fora de ordem (seq {seq})")
        try:
            text = AESGCM(self._recv_key).decrypt(
                header[24:], sealed, self._aad(_FROM_DEVICE, header)
            )
        except InvalidTag:
            raise SeestarAuthenticationError("Registo rpc1 falhou a autenticação")
        self._recv_seq = seq
        return text.decode("utf-8")


def discover_key_path(explicit: str | None = None) -> str | None:
    """Devolve o primeiro caminho de chave PEM que existe, ou ``None``.

    Ordem de descoberta: caminho explícito → ``SEESTAR_KEY_PATH`` →
    ``seestar.pem`` no diretório atual → ``~/.seestarpy/seestar.pem``.
    """
    candidates: list[str | None] = [explicit, os.environ.get("SEESTAR_KEY_PATH")]
    candidates.append(str(Path.cwd() / "seestar.pem"))
    candidates.append(str(Path.home() / ".seestarpy" / "seestar.pem"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _open_key_envelope(key_path: str, envelope: dict[str, Any], challenge: str) -> bytes:
    """Desempacota ``key_envelope.data`` com a chave privada → segredo de 48 bytes."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

    for field, want in _ENVELOPE_FIELDS.items():
        if envelope.get(field) != want:
            raise SeestarAuthenticationError(
                f"Envelope de chave não suportado: {field}={envelope.get(field)!r}, "
                f"esperado {want!r}"
            )
    try:
        with open(key_path, "rb") as handle:
            private_key = serialization.load_pem_private_key(handle.read(), password=None)
        if not isinstance(private_key, RSAPrivateKey):
            raise SeestarAuthenticationError("A chave PEM do Seestar tem de ser uma chave RSA.")
        secret = private_key.decrypt(
            base64.b64decode(envelope.get("data") or ""),
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=_ENVELOPE_LABEL + challenge.encode("utf-8"),
            ),
        )
    except (ValueError, TypeError) as exc:
        raise SeestarAuthenticationError(
            f"Não foi possível desempacotar o envelope de chave do firmware ({exc}). "
            f"O telescópio aceitou a assinatura, pelo que isto é inesperado."
        )
    if len(secret) != 48:
        raise SeestarAuthenticationError(
            f"O envelope de chave continha {len(secret)} bytes, esperados 48"
        )
    return secret


class SeestarWifiClient:
    """Cliente de listagem e download de ficheiros do Seestar S50 por WiFi.

    Usa uma única ligação TCP persistente à porta 4700 (JSON-RPC) para o
    handshake e a listagem, e pedidos HTTP independentes à porta 80 para os
    downloads. O cliente não apaga ficheiros no telescópio.
    """

    def __init__(
        self,
        host: str,
        key_path: str | None = None,
        rpc_port: int = RPC_PORT,
        http_port: int = HTTP_PORT,
        timeout: float = 15.0,
    ):
        host = str(host or "").strip()
        if not host:
            raise SeestarConfigError("Endereço do Seestar não configurado (SEESTAR_HOST).")
        if any(ch in host for ch in ("/", "\\", " ", "@", "?")):
            raise SeestarConfigError("Endereço do Seestar inválido.")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise SeestarConfigError(
                "Endereço do Seestar inválido. Apenas endereços IPv4 ou IPv6 são permitidos."
            )
        if not 1 <= int(rpc_port) <= 65535 or not 1 <= int(http_port) <= 65535:
            raise SeestarConfigError("Porto do Seestar inválido.")
        self.host = host
        self.rpc_port = int(rpc_port)
        self.http_port = int(http_port)
        self.timeout = float(timeout)
        self._key_path = key_path
        self._sock: socket.socket | None = None
        self._session: SecureSession | None = None
        self._buf = ""
        self._next_id = 1
        self._authenticated = False

    # -- gestão da chave PEM --------------------------------------------------

    def _resolve_key_path(self) -> str | None:
        if self._key_path is not None:
            return self._key_path
        return discover_key_path()

    # -- ligação e handshake --------------------------------------------------

    def connect(self) -> None:
        """Abre a ligação TCP e executa o handshake de autenticação (idempotente)."""
        if self._sock is not None and self._authenticated:
            return
        self.close()
        try:
            sock = socket.create_connection((self.host, self.rpc_port), timeout=self.timeout)
        except OSError as exc:
            raise SeestarConnectionError(
                f"Não foi possível ligar a {self.host}:{self.rpc_port}: {exc}"
            )
        sock.settimeout(self.timeout)
        self._sock = sock
        self._buf = ""
        self._run_handshake()
        self._authenticated = True

    def close(self) -> None:
        """Fecha a ligação e repõe o estado de autenticação."""
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._session = None
        self._authenticated = False
        self._buf = ""

    def __enter__(self) -> SeestarWifiClient:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _encode(self, msg: dict[str, Any]) -> bytes:
        text = json.dumps(msg)
        if self._session is not None:
            text = self._session.wrap(text)
        return (text + "\r\n").encode("utf-8")

    def _send_recv(self, msg: dict[str, Any]) -> dict[str, Any]:
        """Envia uma mensagem e lê a resposta cujo ``id`` coincide.

        O Seestar interpola eventos não solicitados (``PiStatus``, ``temp``, …)
        no mesmo socket, pelo que o primeiro quadro após um comando não é
        necessariamente a respetiva resposta. Lê-se quadros até um trazer o
        mesmo ``id`` que foi enviado, saltando eventos e quadros obsoletos.
        """
        sock = self._sock
        if sock is None:
            raise SeestarConnectionError("Socket não ligado ao Seestar.")
        want = msg.get("id")
        try:
            sock.sendall(self._encode(msg))
        except OSError as exc:
            raise SeestarConnectionError(f"Falha ao enviar para o Seestar: {exc}")
        while True:
            while "\r\n" not in self._buf:
                try:
                    chunk = sock.recv(4096).decode("utf-8")
                except OSError as exc:
                    raise SeestarConnectionError(f"Falha ao receber do Seestar: {exc}")
                if not chunk:
                    raise SeestarConnectionError("Ligação fechada pelo Seestar.")
                self._buf += chunk
            line, self._buf = self._buf.split("\r\n", 1)
            if not line:
                continue
            if self._session is not None:
                line = self._session.unwrap(line)
            try:
                frame = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(frame, dict):
                continue
            if want is None or frame.get("id") == want:
                return frame

    def _run_handshake(self) -> None:
        """Executa o handshake de 3 passos (RSA-SHA1 + opcional cifra rpc1)."""
        key_path = self._resolve_key_path()
        if key_path is None:
            logger.info(
                "Chave PEM do Seestar não configurada; a ligar sem autenticação "
                "(assumindo firmware antigo)."
            )
            return

        # Passo 1 — pedir o challenge
        resp = self._send_recv(
            {"id": _ID_GET_VERIFY, "method": "get_verify_str", "params": "verify"}
        )
        code = resp.get("code")
        if code == 103:
            # Método inexistente — firmware antigo, sem autenticação.
            logger.info("Firmware do Seestar não exige autenticação (code 103).")
            return
        result = resp.get("result")
        challenge = result.get("str") if isinstance(result, dict) else result
        if not isinstance(challenge, str) or challenge == "":
            # Sem challenge válido — tratar como firmware antigo.
            logger.info("Sem challenge válido do Seestar; a assumir firmware antigo.")
            return

        # Passo 2 — assinar e enviar
        sig = self._sign_challenge(key_path, challenge)
        resp = self._send_recv(
            {
                "id": _ID_VERIFY,
                "method": "verify_client",
                "params": {"sign": sig, "data": challenge},
            }
        )
        if resp.get("code") != 0:
            raise SeestarAuthenticationError(
                f"O telescópio rejeitou o verify_client (code={resp.get('code')}). "
                f"A chave de assinatura não corresponde a este firmware — extraia "
                f"a chave do APK correspondente."
            )
        self._session = self._session_from_verify(resp, key_path, challenge)

        # Passo 3 — confirmar. Numa ligação rpc1 esta mensagem já vai cifrada.
        resp = self._send_recv(
            {"id": _ID_PI_VERIFIED, "method": "pi_is_verified", "params": "verify"}
        )
        if resp.get("code") != 0:
            # Não fatal — espelha o comportamento da app oficial.
            logger.warning("pi_is_verified devolveu code=%s — a continuar.", resp.get("code"))
        logger.info(
            "Handshake do Seestar concluído%s.",
            " (cifragem rpc1 ativa)" if self._session is not None else "",
        )

    @staticmethod
    def _sign_challenge(key_path: str, challenge: str) -> str:
        """Assina o ``challenge`` com RSA-SHA1/PKCS#1 v1.5 e devolve base64."""
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

        with open(key_path, "rb") as handle:
            private_key = serialization.load_pem_private_key(handle.read(), password=None)
        if not isinstance(private_key, RSAPrivateKey):
            raise SeestarAuthenticationError("A chave PEM do Seestar tem de ser uma chave RSA.")
        signature = private_key.sign(challenge.encode("utf-8"), padding.PKCS1v15(), hashes.SHA1())
        return base64.b64encode(signature).decode("ascii")

    @staticmethod
    def _session_from_verify(
        resp: dict[str, Any], key_path: str, challenge: str
    ) -> SecureSession | None:
        """Devolve uma :class:`SecureSession` se o ``verify_client`` negociou rpc1.

        Firmware até 9.31 responde ``result: 0``; 9.75 acrescenta um
        ``key_envelope`` usado só para campos de password Wi-Fi (sem
        ``msg_fmt``, ou ``"enc1"``); 10.03 define ``msg_fmt: "rpc1"``.
        """
        result = resp.get("result")
        envelope = result.get("key_envelope") if isinstance(result, dict) else None
        if not isinstance(envelope, dict):
            return None
        fmt = envelope.get("msg_fmt", "none")
        if fmt in ("none", "enc1"):
            return None
        if fmt != "rpc1":
            raise SeestarAuthenticationError(
                f"O telescópio pediu o formato de mensagem {fmt!r}, não suportado."
            )
        return SecureSession(_open_key_envelope(key_path, envelope, challenge))

    # -- chamadas JSON-RPC de dados ------------------------------------------

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        """Envia um comando JSON-RPC e devolve o campo ``result`` da resposta.

        Levanta :class:`SeestarConnectionError` se o firmware devolver um código
        de erro não nulo (os comandos de dados esperam ``code == 0``).
        """
        self.connect()
        cmd_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"id": cmd_id, "method": method, "verify": True}
        if params is not None:
            msg["params"] = params
        resp = self._send_recv(msg)
        code = resp.get("code")
        if code not in (0, None):
            raise SeestarConnectionError(
                f"O Seestar devolveu o código {code} para {method}: {resp.get('error')}"
            )
        return resp.get("result")

    def get_albums(self) -> Any:
        """Devolve os grupos e álbuns do disco interno (``result.path`` + ``result.list``)."""
        return self.call("get_albums")

    def get_img_file_page_number(self, directory: str, skip_avi: bool = False) -> Any:
        """Define o contexto de directório no firmware e devolve o nº de páginas."""
        return self.call("get_img_file_page_number", {"dir": directory, "skip_avi": skip_avi})

    def get_img_file_page_name(self, page: int = 0) -> Any:
        """Devolve a listagem de ficheiros de uma página (até 20 entradas)."""
        return self.call("get_img_file_page_name", {"page": page})

    @staticmethod
    def _as_page_count(value: Any) -> int:
        """Normaliza o nº de páginas devolvido por ``get_img_file_page_number``."""
        if isinstance(value, dict):
            for key in ("count", "pages", "page_count", "total"):
                if key in value:
                    value = value[key]
                    break
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    def list_files(self, image_extensions: set[str] | None = None) -> list[dict[str, Any]]:
        """Lista todos os ficheiros de imagem de todos os álbuns.

        Percorre ``get_albums`` → para cada álbum ``get_img_file_page_number``
        + ``get_img_file_page_name`` (paginado). Devolve uma lista de
        dicionários com ``remote_path`` (caminho relativo à raiz HTTP),
        ``name`` e ``size_k``. Quando ``image_extensions`` é fornecido, só são
        incluídos ficheiros com essas extensões.

        O contexto de directório é definido por álbum e consumido página a
        página sem intercalação, conforme exige o firmware.
        """
        albums = self.get_albums()
        root = "MyWorks"
        groups: list[Any] = []
        if isinstance(albums, dict):
            root = albums.get("path") or root
            groups = albums.get("list") or []
        elif isinstance(albums, list):
            groups = albums

        files: list[dict[str, Any]] = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            for album in group.get("files") or []:
                if not isinstance(album, dict):
                    continue
                album_name = album.get("name")
                if not album_name:
                    continue
                album_dir = f"{root}/{album_name}"
                try:
                    page_count = self._as_page_count(self.get_img_file_page_number(album_dir))
                except SeestarConnectionError as exc:
                    logger.warning("Álbum %s inacessível: %s", album_name, exc)
                    continue
                for page in range(page_count):
                    try:
                        entries = self.get_img_file_page_name(page)
                    except SeestarConnectionError as exc:
                        logger.warning("Página %d de %s inacessível: %s", page, album_name, exc)
                        break
                    if not isinstance(entries, list):
                        continue
                    for entry in entries:
                        if not isinstance(entry, dict) or entry.get("is_dir"):
                            continue
                        name = entry.get("name")
                        if not name:
                            continue
                        if image_extensions is not None:
                            suffix = Path(str(name)).suffix.lower()
                            if suffix not in image_extensions:
                                continue
                        files.append(
                            {
                                "remote_path": f"{album_dir}/{name}",
                                "name": name,
                                "size_k": entry.get("size_k"),
                            }
                        )
        return files

    def http_url(self, remote_path: str) -> str:
        """Constrói o URL HTTP de um ficheiro no servidor embutido do Seestar."""
        return f"http://{self.host}:{self.http_port}/{quote(remote_path, safe='/')}"

    def download_file(self, remote_path: str, dest_path: str | Path) -> int:
        """Descarrega um ficheiro via HTTP (porta 80) para ``dest_path``.

        Faz streaming em blocos de 1 MiB para limitar a memória no Raspberry Pi.
        Devolve o número de bytes escritos.
        """
        url = self.http_url(remote_path)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with requests.get(url, stream=True, timeout=120) as resp:
                if resp.status_code != 200:
                    raise SeestarConnectionError(
                        f"HTTP {resp.status_code} ao descarregar {remote_path}."
                    )
                written = 0
                with open(dest, "wb") as handle:
                    for chunk in resp.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            handle.write(chunk)
                            written += len(chunk)
        except requests.RequestException as exc:
            raise SeestarConnectionError(f"Falha de rede ao descarregar {remote_path}: {exc}")
        return written
