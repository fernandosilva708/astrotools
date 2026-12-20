# SPDX-License-Identifier: GPL-2.0-only
import logging
import os
from pathlib import Path

import requests as http
from flask import current_app, has_app_context, has_request_context
from flask_login import current_user

from app.timezone_utils import DEFAULT_TIMEZONE

logger = logging.getLogger(__name__)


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


def safe_get(url, params=None, timeout=10):
    """Executa um pedido GET de forma segura com tratamento de erros padronizado."""
    try:
        response = http.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response
    except http.exceptions.Timeout:
        logger.error(f"Timeout ao contactar {url}")
        raise Exception("O servidor remoto demorou demasiado tempo a responder.")
    except http.exceptions.HTTPError as e:
        status = e.response.status_code if e.response is not None else "desconhecido"
        logger.error(f"Erro HTTP {status} ao contactar {url}")
        raise Exception(f"Erro do serviço remoto (Código: {status})") from e
    except Exception as e:
        logger.error(f"Erro inesperado ao contactar {url}: {str(e)}")
        raise Exception("Erro de ligação ao serviço.")
