# SPDX-License-Identifier: GPL-2.0-only
import ipaddress
import logging
import os
import socket
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

import requests as http
from flask import current_app, flash, has_app_context, has_request_context
from flask_login import current_user

from app.timezone_utils import DEFAULT_TIMEZONE

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger("astrotools.audit")


def audit_action(
    action: str, *, actor: str, count: int = 0, reason: str = "", **details: Any
) -> None:
    """Regista uma acção destrutiva ou de retenção em log estruturado.

    Os campos ``action``, ``actor`` (utilizador, ``cli`` ou ``system``),
    ``count`` e ``reason`` são emitidos num objecto ``audit`` no formato JSON
    e também presentes na mensagem de texto, permitindo auditoria em journald
    ou no ficheiro ``backup_sync.log`` sem exigir uma tabela adicional na BD.
    """
    payload = {"action": action, "actor": actor, "count": int(count), "reason": reason, **details}
    audit_logger.info(
        "AUDIT %s actor=%s count=%d reason=%s",
        action,
        actor,
        count,
        reason,
        extra={"audit": payload},
    )


# Intervalos reservados que não devem ser alcançados a partir do exterior
_RESERVED_RANGES = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _is_public_ip(addr) -> bool:
    """Indica se um endereço IP é público (não reservado/privado/loopback).

    Normaliza IPv4-mapped IPv6 (``::ffff:127.0.0.1``) para IPv4 antes de avaliar,
    evitando que representações mapeadas contornem o filtro de intervalos reservados.
    """
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    for network in _RESERVED_RANGES:
        if addr in network:
            return False
    return True


def _is_safe_url(url: str) -> bool:
    """Verifica se a URL é segura para pedidos HTTP internos.

    Bloqueia esquemas não permitidos, IPs privados/reservados e nomes de
    anfitrião que resolvam para endereços de loopback ou de rede privada.
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return False

    # Apenas HTTP e HTTPS são permitidos
    if parsed.scheme not in ("http", "https"):
        return False

    hostname = parsed.hostname
    if not hostname:
        return False

    # Bloqueio explícito de loopback e domínios especiais
    if hostname in ("localhost", "localhost.localdomain", "0.0.0.0"):
        return False

    try:
        addr = ipaddress.ip_address(hostname)
        return _is_public_ip(addr)
    except ValueError:
        pass

    # Para nomes de anfitrião, verificar se resolvem para IPs privados
    try:
        infos = socket.getaddrinfo(hostname, None)
        if not infos:
            return False
        for info in infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
                if not _is_public_ip(ip):
                    return False
            except (ValueError, IndexError):
                continue
        return True
    except Exception:
        return False


class LocationService:
    @staticmethod
    def get_current_location():
        """Retorna o objeto Location padrão do utilizador ou valores de fallback (Lisboa)."""
        if (
            has_request_context()
            and current_user.is_authenticated
            and current_user.default_location
        ):
            return current_user.default_location

        # Fallback para Lisboa
        class FallbackLocation:
            name = "Lisboa (Default)"
            latitude = 38.7223
            longitude = -9.1393
            elevation = 45.0
            timezone = DEFAULT_TIMEZONE

        return FallbackLocation()


def get_project_root() -> Path:
    """Devolve o directório raiz do projecto AstroTools."""
    return Path(__file__).resolve().parent.parent


def resolve_project_path(value: str | Path) -> Path:
    """Resolve um caminho configurado, relativo à raiz do projecto quando necessário."""
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = get_project_root() / path
    return path.resolve()


def validate_directory_setting(value: str | None, label: str, *, writable: bool = False) -> str:
    """Valida um caminho de directório configurável e rejeita traversal/controlos."""
    text = (value or "").strip()
    if not text:
        return ""
    if any(char in text for char in ("\x00", "\n", "\r")):
        raise ValueError(f"{label} contém caracteres inválidos.")
    raw_path = Path(text).expanduser()
    if ".." in raw_path.parts:
        raise ValueError(f"{label} não pode conter segmentos '..'.")
    resolved = resolve_project_path(raw_path)
    if not resolved.exists():
        raise ValueError(f"{label} não existe: {resolved}")
    if not resolved.is_dir():
        raise ValueError(f"{label} deve ser um directório: {resolved}")
    if writable and not os.access(resolved, os.W_OK):
        raise ValueError(f"{label} não é gravável: {resolved}")
    return str(resolved)


def validate_path_text(value: str | None, label: str) -> str:
    """Valida sintacticamente um caminho configurável sem exigir que exista."""
    text = (value or "").strip()
    if not text:
        return ""
    if any(char in text for char in ("\x00", "\n", "\r")):
        raise ValueError(f"{label} contém caracteres inválidos.")
    if ".." in Path(text).expanduser().parts:
        raise ValueError(f"{label} não pode conter segmentos '..'.")
    return text


def get_gallery_upload_dir() -> Path:
    """Devolve o directório activo de uploads da galeria, respeitando a BD dinamicamente."""
    configured = None
    if has_app_context():
        from app import get_runtime_config

        configured = get_runtime_config("GALLERY_UPLOAD_FOLDER")
        if not configured:
            configured = current_app.config.get("GALLERY_UPLOAD_FOLDER")
    if not configured:
        configured = "uploads/gallery"
    configured_text = str(configured).strip()
    if any(char in configured_text for char in ("\x00", "\n", "\r")):
        raise ValueError("O caminho de uploads da galeria contém caracteres inválidos.")
    raw_path = Path(configured_text).expanduser()
    if ".." in raw_path.parts:
        raise ValueError("O caminho de uploads da galeria não pode conter segmentos '..'.")
    path = resolve_project_path(raw_path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def format_exposure(total_seconds: float | None) -> str:
    """Formata o tempo de exposição total (segundos) de forma neutra em idioma.

    Devolve um traço quando não há registo de exposição; acima de uma hora
    omite os segundos para manter os cartões legíveis em ecrãs pequenos.
    Consumido pelas páginas de estatísticas do diário e da galeria.
    """
    if not total_seconds or total_seconds <= 0:
        return "—"
    total = int(round(total_seconds))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def get_min_free_gb() -> float:
    """Mínimo de espaço livre em disco exigido antes de importar/copiar (I4)."""
    if has_app_context():
        return float(current_app.config.get("BACKUP_MIN_FREE_GB", 5.0))
    return float(os.getenv("BACKUP_MIN_FREE_GB", "5.0"))


def safe_get(url, params=None, timeout=10):
    """Executa um pedido GET de forma segura com tratamento de erros padronizado."""
    if not _is_safe_url(url):
        logger.warning("Pedido SSRF bloqueado para %s", url)
        raise Exception("URL alvo não permitida.")
    try:
        response = http.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response
    except http.exceptions.Timeout:
        logger.error("Timeout ao contactar %s", url)
        raise Exception("O servidor remoto demorou demasiado tempo a responder.")
    except http.exceptions.HTTPError as e:
        status = e.response.status_code if e.response is not None else "desconhecido"
        logger.error("Erro HTTP %s ao contactar %s", status, url)
        raise Exception(f"Erro do serviço remoto (Código: {status})") from e
    except Exception as e:
        logger.error("Erro inesperado ao contactar %s: %s", url, e)
        raise Exception("Erro de ligação ao serviço.")


def flash_i18n(key: str, fallback: str, category: str = "info", **variables: object) -> None:
    """Grava uma mensagem flash traduzível (auditoria i18n).

    O payload é um dicionário ``{"key", "vars", "fallback"}``: a ``base.html``
    apresenta a ``fallback`` como texto visível (segurança sem JS) e o motor
    i18n do cliente substitui o conteúdo pela tradução de ``key`` quando o JS
    está ativo. As ``variables`` são interpoladas nos marcadores ``{nome}``
    do valor traduzido (ex.: ``t("chave", {nome: ...})``) e também na própria
    ``fallback`` (formatação segura: sem marcadores ou com chaves literais não
    interpoláveis a fallback é apresentada tal qual).
    """
    if variables:
        try:
            fallback = fallback.format(**variables)
        except (KeyError, IndexError, ValueError):
            # Fallback com chaves literais (ex.: JSON) — mantém-se sem interpolar.
            pass
    # O stub do Flask tipa message como str, mas o runtime aceita qualquer
    # payload serializável na sessão (o dicionário é convertido para JSON).
    flash(cast(Any, {"key": key, "vars": variables, "fallback": fallback}), category)


def i18n_reason(text: str, key: str, **variables: object) -> dict:
    """Constrói uma razão traduzível para relatórios (veredictos e saúde).

    ``text`` é o fallback visível em PT; ``key`` e ``variables`` permitem ao
    motor i18n do cliente traduzir e interpolar os marcadores ``{nome}``
    (atribuídos via ``data-i18n``/``data-i18n-vars`` nos templates). Os
    consumidores que só precisam do texto (alertas ntfy) leem ``text``.
    """
    return {"text": text, "key": key, "vars": variables}
