# SPDX-License-Identifier: GPL-2.0-only
import logging

from flask import Blueprint, Response, render_template, request
from flask_login import login_required

from app import get_runtime_config
from app.utils import _is_safe_url, safe_get

logger = logging.getLogger(__name__)
telescopius_bp = Blueprint("telescopius", __name__)


@telescopius_bp.route("/")
@login_required
def index():
    return render_template("telescopius/index.html")


@telescopius_bp.route("/proxy")
@login_required
def proxy():
    """Encaminha pedidos para o Telescopius com tratamento de erros centralizado."""
    base_url = get_runtime_config("TELESCOPIUS_BASE_URL", "https://telescopius.com")
    if not isinstance(base_url, str) or not _is_safe_url(base_url):
        logger.warning("Tentativa de SSRF via TELESCOPIUS_BASE_URL bloqueada.")
        return Response("Configuração TELESCOPIUS_BASE_URL não permitida.", status=502)

    path = request.args.get("path", "/")
    if not path.startswith("/"):
        path = "/" + path
    url = f"{base_url}{path}"

    params = {k: v for k, v in request.args.items() if k != "path"}

    try:
        resp = safe_get(url, params=params)
        excluded_headers = ["content-encoding", "content-length", "transfer-encoding", "connection"]
        headers = [
            (name, value)
            for (name, value) in resp.headers.items()
            if name.lower() not in excluded_headers
        ]
        return Response(resp.content, resp.status_code, headers)
    except Exception:
        logger.exception("Erro no proxy do Telescopius para %s", url)
        return Response("Erro ao contactar o serviço Telescopius.", status=502)
