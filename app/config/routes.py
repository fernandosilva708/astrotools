# SPDX-License-Identifier: GPL-2.0-only
from pathlib import Path

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from app import db
from app.models import AppConfig, Location

config_bp = Blueprint("config", __name__)

ALLOWED_AVATAR_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def update_app_config(key, value):
    """Atualiza ou cria uma chave de configuração global na base de dados."""
    config = AppConfig.query.filter_by(key=key).first()
    if not config:
        config = AppConfig(key=key, value=value)
        db.session.add(config)
    else:
        config.value = value


def safe_float(val, default=0.0):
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

        # Atualização de chaves e URLs de APIs externas
        current_user.astrometry_api_key = request.form.get(
            "astrometry_key", current_user.astrometry_api_key
        )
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
    return render_template("config/index.html", locations=locations, configs=configs)


@config_bp.route("/avatar/<path:filename>")
@login_required
def serve_avatar(filename):
    """Serve ficheiros estáticos de avatares com segurança."""
    avatar_dir = Path(current_app.root_path).parent / "uploads" / "avatars"
    return send_from_directory(avatar_dir, filename)
