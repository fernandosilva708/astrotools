# SPDX-License-Identifier: GPL-2.0-only
import logging

import requests as http
from flask import has_request_context
from flask_login import current_user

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

        return FallbackLocation()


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
