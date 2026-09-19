# SPDX-License-Identifier: GPL-2.0-only
"""Rotas e controladores de configuração de utilizador e definições globais."""

from pathlib import Path

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from app import db
from app.astrometry.services import (
    AstrometrySettingsService,
    ConnectivityService,
)
from app.models import AppConfig, Location

config_bp = Blueprint("config", __name__)

ALLOWED_AVATAR_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def update_app_config(key: str, value: str | None) -> None:
    """Atualiza ou cria uma chave de configuração global na base de dados."""
    config = AppConfig.query.filter_by(key=key).first()
    if not config:
        config = AppConfig(key=key, value=value)
        db.session.add(config)
    else:
        config.value = value


def safe_float(val: str | None, default: float = 0.0) -> float:
    """Converte com segurança uma string para float com valor de recurso."""
    try:
        if val is None or str(val).strip() == "":
            return default
        return float(val)
    except (ValueError, TypeError):
        return default


@config_bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    """Gere as definições de perfil, localizações geográficas e integrações de sistema."""
    if request.method == "POST":
        # Ação especial de remoção da chave de API do Astrometry.net
        action = request.form.get("action")
        if action == "remove_astrometry_key":
            current_user.astrometry_api_key = None
            db.session.commit()
            flash("Chave da API do Astrometry.net removida com sucesso.", "success")
            return redirect(url_for("config.index"))

        # Atualização de dados de perfil do utilizador
        current_user.username = (
            request.form.get("username", current_user.username).strip() or current_user.username
        )
        current_user.email = (
            request.form.get("email", current_user.email).strip() or current_user.email
        )

        # Gestão e validação do upload do avatar
        avatar_file = request.files.get("avatar")
        if avatar_file and avatar_file.filename:
            safe_name = f"user_{current_user.id}_{secure_filename(avatar_file.filename)}"
            ext = Path(safe_name).suffix.lower()
            if ext not in ALLOWED_AVATAR_EXTENSIONS:
                flash(
                    "Formato de avatar inválido. Formatos suportados: PNG, JPG, GIF, WebP.",
                    "warning",
                )
            else:
                avatar_dir = Path(current_app.root_path).parent / "uploads" / "avatars"
                avatar_dir.mkdir(parents=True, exist_ok=True)

                # Remoção segura do avatar anterior
                if current_user.avatar_filename:
                    old_avatar_path = avatar_dir / current_user.avatar_filename
                    try:
                        if old_avatar_path.exists():
                            old_avatar_path.unlink()
                    except Exception:
                        pass

                avatar_filepath = avatar_dir / safe_name
                avatar_file.save(avatar_filepath)
                current_user.avatar_filename = safe_name

        # Alteração de palavra-passe com validação da palavra-passe atual
        new_password = request.form.get("new_password")
        if new_password:
            current_password = request.form.get("current_password")
            if not current_password or not current_user.check_password(current_password):
                flash(
                    "A palavra-passe atual está incorreta. As alterações não foram gravadas.",
                    "danger",
                )
                return redirect(url_for("config.index"))
            current_user.set_password(new_password)

        # Atualização segura da chave da API do Astrometry.net
        new_key_input = request.form.get("astrometry_key", "").strip()
        masked_current = AstrometrySettingsService.mask_key(current_user.astrometry_api_key)
        # Se for diferente do valor mascarado e não vazio, atualiza com a nova chave cifrada
        if new_key_input and new_key_input != masked_current and "*" not in new_key_input:
            current_user.astrometry_api_key = new_key_input

        current_user.telescopius_base_url = request.form.get(
            "telescopius_url", current_user.telescopius_base_url
        )

        update_app_config("SEESTAR_IMPORT_PATH", request.form.get("seestar_path"))
        update_app_config("RCLONE_REMOTE", request.form.get("rclone_remote"))
        update_app_config("RCLONE_PATH", request.form.get("rclone_path"))

        # Adição de nova localização geográfica
        loc_name = request.form.get("loc_name", "").strip()
        if loc_name:
            new_loc = Location(
                name=loc_name,
                latitude=safe_float(request.form.get("lat"), 0.0),
                longitude=safe_float(request.form.get("lon"), 0.0),
                elevation=safe_float(request.form.get("elev"), 0.0),
                user_id=current_user.id,
            )
            db.session.add(new_loc)
            db.session.commit()
            current_user.default_location_id = new_loc.id

        db.session.commit()
        flash("Configurações atualizadas com sucesso.", "success")
        return redirect(url_for("config.index"))

    locations = Location.query.filter_by(user_id=current_user.id).all()
    configs = {c.key: c.value for c in AppConfig.query.all()}

    # Informações de estado e mascaramento da chave Astrometry.net
    astrometry_key_raw = current_user.astrometry_api_key
    masked_astrometry_key = AstrometrySettingsService.mask_key(astrometry_key_raw)
    is_astrometry_configured = bool(astrometry_key_raw)

    return render_template(
        "config/index.html",
        locations=locations,
        configs=configs,
        masked_astrometry_key=masked_astrometry_key,
        is_astrometry_configured=is_astrometry_configured,
    )


@config_bp.route("/test-astrometry", methods=["POST"])
@login_required
def test_astrometry():
    """Testa a ligação e autenticação com o serviço Astrometry.net."""
    key = current_user.astrometry_api_key or current_app.config.get("ASTROMETRY_API_KEY")
    if not key:
        return (
            jsonify(
                {
                    "success": False,
                    "message": "Nenhuma chave de API configurada para testar.",
                }
            ),
            400,
        )

    if not ConnectivityService.check_internet():
        return (
            jsonify(
                {
                    "success": False,
                    "message": "Sem ligação à Internet para efetuar o teste de autenticação.",
                }
            ),
            503,
        )

    valid, msg = AstrometrySettingsService.test_connection(key)
    return jsonify({"success": valid, "message": msg})


@config_bp.route("/avatar/<path:filename>")
@login_required
def serve_avatar(filename: str):
    """Serve ficheiros estáticos de avatares com segurança."""
    avatar_dir = Path(current_app.root_path).parent / "uploads" / "avatars"
    return send_from_directory(avatar_dir, filename)
