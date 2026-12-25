# SPDX-License-Identifier: GPL-2.0-only
import logging

from flask import Blueprint, Response, render_template, request
from flask_login import current_user, login_required

from app import get_runtime_config
from app.utils import _is_safe_url, safe_get

logger = logging.getLogger(__name__)
telescopius_bp = Blueprint("telescopius", __name__)


def _resolve_base_url():
    """Determina a URL base do Telescopius: a do utilizador tem prioridade sobre a global."""
    user_url = getattr(current_user, "telescopius_base_url", None)
    if user_url:
        return user_url
    return get_runtime_config("TELESCOPIUS_BASE_URL", "https://telescopius.com")


@telescopius_bp.route("/")
@login_required
def index():
    return render_template("telescopius/index.html", base_url=_resolve_base_url())


@telescopius_bp.route("/proxy")
@login_required
def proxy():
    """Encaminha pedidos para o Telescopius com tratamento de erros centralizado."""
    base_url = _resolve_base_url()
    if not isinstance(base_url, str) or not _is_safe_url(base_url):
        logger.warning("Tentativa de SSRF via URL base do Telescopius bloqueada.")
        return Response("Configuração do Telescopius não permitida.", status=502)

    path = request.args.get("path", "/")
    if not path.startswith("/"):
        path = "/" + path
    url = f"{base_url}{path}"

    params = {k: v for k, v in request.args.items() if k != "path"}

    try:
        resp = safe_get(url, params=params)
        # Headers de transporte (recalculados pela Response) e cookies do
        # serviço remoto: um "Set-Cookie" do Telescopius (ex.: "session")
        # seria aplicado ao domínio AstroTools e podia sobrescrever o cookie
        # de sessão local, desligando o utilizador.
        excluded_headers = [
            "content-encoding",
            "content-length",
            "transfer-encoding",
            "connection",
            "set-cookie",
        ]
        headers = [
            (name, value)
            for (name, value) in resp.headers.items()
            if name.lower() not in excluded_headers
        ]
        return Response(resp.content, resp.status_code, headers)
    except Exception:
        logger.exception("Erro no proxy do Telescopius para %s", url)
        return Response("Erro ao contactar o serviço Telescopius.", status=502)
