# SPDX-License-Identifier: GPL-2.0-only
import re
from urllib.parse import urlparse

from flask import (
    Blueprint,
    current_app,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user

from app import db
from app.models import User
from app.security import password_policy_message, rate_limiter, validate_password_policy_items
from app.utils import flash_i18n

auth_bp = Blueprint("auth", __name__)


SAFE_URL_SCHEMES = {"http", "https"}


def is_safe_url(target):
    """Valida que a URL de redirecionamento é segura (mesmo domínio, http/https)."""
    ref_url = urlparse(request.host_url)
    test_url = urlparse(target)
    if test_url.scheme not in SAFE_URL_SCHEMES:
        return False
    # Bloqueia URLs protocol-relative (//evil.com) e verifica mesmo domínio
    if not test_url.netloc:
        return False
    return ref_url.netloc == test_url.netloc


def _client_rate_key(action: str, identity: str = "") -> str:
    remote_addr = request.remote_addr or "local"
    identity_part = identity.lower() if identity else ""
    return f"{action}:{remote_addr}:{identity_part}"


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        remember = bool(request.form.get("remember"))

        limit = int(current_app.config.get("AUTH_RATE_LIMIT_LOGIN", 10))
        window = int(current_app.config.get("AUTH_RATE_LIMIT_WINDOW_SECONDS", 300))
        # Limite global por IP (todos os usernames) + limite por (IP, utilizador),
        # para impedir que um atacante varie usernames desde a mesma origem.
        allowed_ip, retry_ip = rate_limiter.check(
            _client_rate_key("login_ip"), limit=limit * 3, window_seconds=window
        )
        if not allowed_ip:
            flash_i18n(
                "auth_rate_limit_login",
                f"Demasiadas tentativas de início de sessão. Aguarde {retry_ip} segundos.",
                "danger",
                seconds=retry_ip,
            )
            response = make_response(render_template("auth/login.html"), 429)
            response.headers["Retry-After"] = str(retry_ip)
            return response
        allowed, retry_after = rate_limiter.check(
            _client_rate_key("login", username), limit=limit, window_seconds=window
        )
        if not allowed:
            flash_i18n(
                "auth_rate_limit_login",
                f"Demasiadas tentativas de início de sessão. Aguarde {retry_after} segundos.",
                "danger",
                seconds=retry_after,
            )
            response = make_response(render_template("auth/login.html"), 429)
            response.headers["Retry-After"] = str(retry_after)
            return response

        user = User.query.filter_by(username=username).first()
        if user and user.check_password(password):
            rate_limiter.reset(_client_rate_key("login", username))
            login_user(user, remember=remember)
            next_page = request.args.get("next")
            if next_page and not is_safe_url(next_page):
                return redirect(url_for("dashboard.index"))
            return redirect(next_page or url_for("dashboard.index"))
        flash_i18n(
            "auth_invalid_credentials",
            "Nome de utilizador ou palavra-passe inválidos.",
            "danger",
        )
    return render_template("auth/login.html")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")

        limit = int(current_app.config.get("AUTH_RATE_LIMIT_REGISTER", 10))
        window = int(current_app.config.get("AUTH_RATE_LIMIT_WINDOW_SECONDS", 300))
        allowed, retry_after = rate_limiter.check(
            _client_rate_key("register"), limit=limit, window_seconds=window
        )
        if not allowed:
            flash_i18n(
                "auth_rate_limit_register",
                f"Demasiadas tentativas de registo. Aguarde {retry_after} segundos.",
                "danger",
                seconds=retry_after,
            )
            response = make_response(render_template("auth/register.html"), 429)
            response.headers["Retry-After"] = str(retry_after)
            return response

        email_regex = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
        policy_violations = validate_password_policy_items(password, username=username, email=email)

        if not username or not email or not password:
            flash_i18n("auth_all_fields_required", "Todos os campos são obrigatórios.", "warning")
        elif (
            len(username) < 3 or len(username) > 64 or not re.match(r"^[a-zA-Z0-9_.-]+$", username)
        ):
            flash_i18n(
                "auth_username_invalid",
                "Nome de utilizador inválido (use 3 a 64 caracteres alfanuméricos, '.', '_' ou '-').",
                "warning",
            )
        elif not re.match(email_regex, email):
            flash_i18n("auth_email_invalid", "Endereço de e-mail inválido.", "warning")
        elif policy_violations:
            for key, params in policy_violations:
                flash_i18n(key, password_policy_message(key, params), "warning", **params)
        elif User.query.filter_by(username=username).first():
            flash_i18n("auth_username_taken", "Nome de utilizador já em uso.", "warning")
        elif User.query.filter_by(email=email).first():
            flash_i18n("auth_email_registered", "E-mail já registado.", "warning")
        else:
            user = User(username=username, email=email)
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            flash_i18n(
                "auth_account_created",
                "Conta criada com sucesso. Por favor inicie sessão.",
                "success",
            )
            return redirect(url_for("auth.login"))
    return render_template("auth/register.html")


@auth_bp.route("/logout")
@login_required
def logout():
    logout_user()
    flash_i18n("auth_logged_out", "Sessão terminada.", "info")
    return redirect(url_for("auth.login"))
