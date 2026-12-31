# SPDX-License-Identifier: GPL-2.0-only
"""Rotas e controladores de configuração de utilizador e definições globais."""

import ipaddress
import logging
import re
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    abort,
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
from sqlalchemy import func, or_
from werkzeug.utils import secure_filename

from app import db, get_runtime_config
from app.astrometry.services import (
    AstrometrySettingsService,
    ConnectivityService,
)
from app.decorators import admin_required
from app.models import CelestialObject, Location, SystemSetting, User
from app.security import password_policy_message, validate_password_policy_items
from app.timezone_utils import validate_timezone_name
from app.utils import flash_i18n, validate_directory_setting, validate_path_text

logger = logging.getLogger(__name__)

config_bp = Blueprint("config", __name__)

ALLOWED_AVATAR_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}

GLOBAL_CONFIG_FIELDS = {
    "seestar_path": "SEESTAR_IMPORT_PATH",
    "seestar_host": "SEESTAR_HOST",
    "seestar_key_path": "SEESTAR_KEY_PATH",
    "gallery_upload_path": "GALLERY_UPLOAD_FOLDER",
    "rclone_remote": "RCLONE_REMOTE",
    "rclone_path": "RCLONE_PATH",
    "db_backup_keep": "DB_BACKUP_KEEP",
}

UPLOAD_PATH_FIELD_ALIASES = (
    "gallery_upload_path",
    "upload_path",
    "gallery_path",
    "gallery_upload_folder",
    "upload_folder",
)


def update_app_config(key: str, value: str | None) -> None:
    """Atualiza ou cria uma chave de configuração global na BD e no processo atual."""
    config = SystemSetting.query.filter_by(key=key).first()
    if not config:
        config = SystemSetting(key=key, value=value)
        db.session.add(config)
    else:
        config.value = value
    current_app.config[key] = value


def safe_float(val: str | None, default: float = 0.0) -> float:
    """Converte com segurança uma string para float com valor de recurso."""
    try:
        if val is None or str(val).strip() == "":
            return default
        return float(val)
    except (ValueError, TypeError):
        return default


# Mensagens PT (fallback visível) das validações traduzíveis, por chave i18n.
# As rotas emitem estes itens via ``_flash_validation_errors``; as mensagens de
# validação de caminhos (rótulos fornecidos pelo chamador) mantêm-se em PT.
_VALIDATION_MESSAGE_PT: dict[str, str] = {
    "config_seestar_host_invalid": "Endereço do Seestar inválido. Utilize um IPv4 ou IPv6 (ex.: 192.168.88.50).",
    "config_timezone_invalid": "Fuso horário IANA inválido: '{tz}'.",
    "config_location_lat_invalid": "A latitude deve estar entre -90 e 90 graus.",
    "config_location_lon_invalid": "A longitude deve estar entre -180 e 180 graus.",
    "config_location_elev_invalid": "A altitude deve estar entre -500 e 10000 metros.",
    "config_catalog_name_required": "O nome do alvo é obrigatório (máximo 128 caracteres).",
    "config_catalog_name_duplicate": "Já existe um alvo chamado '{name}' no catálogo.",
    "config_catalog_ra_required": "A ascensão reta é obrigatória e deve ser numérica (horas, 0 a 24).",
    "config_catalog_ra_range": "A ascensão reta deve estar entre 0 e 24 horas.",
    "config_catalog_dec_required": "A declinação é obrigatória e deve ser numérica (graus, -90 a 90).",
    "config_catalog_dec_range": "A declinação deve estar entre -90 e 90 graus.",
    "config_catalog_magnitude_numeric": "A magnitude deve ser numérica (ou deixar em branco).",
    "config_catalog_magnitude_range": "A magnitude deve estar entre -30 e 30.",
    "config_catalog_size_numeric": "O tamanho angular deve ser numérico (ou deixar em branco).",
    "config_catalog_size_negative": "O tamanho angular não pode ser negativo.",
    "config_catalog_category_max": "A categoria deve ter no máximo 64 caracteres.",
    "config_catalog_description_max": "A descrição deve ter no máximo 2000 caracteres.",
    "config_db_backup_keep_invalid": "Número de cópias inválido: introduza um inteiro entre 0 e 1000 (0 mantém todas as cópias).",
}


def _flash_validation_errors(items: Iterable[str | tuple[str, dict[str, object]]]) -> None:
    """Apresenta erros de validação: chaves i18n traduzíveis ou strings PT."""
    for item in items:
        if isinstance(item, tuple):
            key, params = item
            # A interpolação das variáveis na fallback é feita por flash_i18n().
            flash_i18n(key, _VALIDATION_MESSAGE_PT[key], "danger", **params)
        else:
            flash(item, "danger")


def _validate_global_config_form() -> tuple[
    dict[str, str | None], list[tuple[str, dict[str, object]] | str]
]:
    """Valida os campos de configuração global antes de os persistir.

    Devolve ``(updates, erros)``: erros traduzíveis como ``(chave, vars)`` e
    erros de validação de caminhos como strings PT (rótulos do chamador).
    """
    updates: dict[str, str | None] = {}
    errors: list[tuple[str, dict[str, object]] | str] = []

    if "seestar_path" in request.form:
        try:
            updates["SEESTAR_IMPORT_PATH"] = validate_directory_setting(
                request.form.get("seestar_path"), "Caminho de importação do Seestar"
            )
        except ValueError as exc:
            errors.append(str(exc))

    # Endereço do Seestar para importação WiFi: vazio desliga a funcionalidade;
    # preenchido tem de ser um IPv4/IPv6 puro (sem esquema nem path).
    if "seestar_host" in request.form:
        host = (request.form.get("seestar_host") or "").strip()
        if host:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                errors.append(("config_seestar_host_invalid", {}))
            else:
                updates["SEESTAR_HOST"] = host
        else:
            updates["SEESTAR_HOST"] = ""

    if "seestar_key_path" in request.form:
        try:
            updates["SEESTAR_KEY_PATH"] = validate_path_text(
                request.form.get("seestar_key_path"), "Chave PEM do Seestar"
            )
        except ValueError as exc:
            errors.append(str(exc))

    upload_field = next((name for name in UPLOAD_PATH_FIELD_ALIASES if name in request.form), None)
    if upload_field is not None:
        try:
            updates["GALLERY_UPLOAD_FOLDER"] = validate_directory_setting(
                request.form.get(upload_field),
                "Caminho de uploads da galeria",
                writable=True,
            )
        except ValueError as exc:
            errors.append(str(exc))

    if "rclone_remote" in request.form:
        try:
            updates["RCLONE_REMOTE"] = validate_path_text(
                request.form.get("rclone_remote"), "Remote do rclone"
            )
        except ValueError as exc:
            errors.append(str(exc))

    if "rclone_path" in request.form:
        try:
            updates["RCLONE_PATH"] = validate_directory_setting(
                request.form.get("rclone_path"), "Caminho do rclone"
            )
        except ValueError as exc:
            errors.append(str(exc))

    # Retenção dos snapshots da base de dados: quantos manter no remoto após
    # cada cópia. Vazio volta à predefinição (30); 0 desliga a poda.
    if "db_backup_keep" in request.form:
        raw = (request.form.get("db_backup_keep") or "").strip()
        keep: int | None = None
        if raw:
            try:
                keep = int(raw)
            except ValueError:
                keep = None
        if raw and (keep is None or not 0 <= keep <= 1000):
            errors.append(("config_db_backup_keep_invalid", {"max": 1000}))
        else:
            updates["DB_BACKUP_KEEP"] = str(keep) if keep is not None else ""

    return updates, errors


@config_bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    """Gere as definições de perfil, localizações geográficas e integrações de sistema."""
    is_admin = bool(current_user.is_admin)

    if request.method == "POST":
        # Acções específicas da página de configurações
        action = request.form.get("action")
        if action == "remove_astrometry_key":
            current_user.astrometry_api_key = None
            db.session.commit()
            flash_i18n(
                "config_astrometry_key_removed",
                "Chave da API do Astrometry.net removida com sucesso.",
                "success",
            )
            return redirect(url_for("config.index"))

        if action == "set_default_location":
            loc_id = request.form.get("location_id", type=int)
            loc = Location.query.get_or_404(loc_id)
            if loc.user_id != current_user.id:
                abort(403)
            current_user.default_location_id = loc.id
            db.session.commit()
            flash_i18n(
                "config_default_location_changed",
                "Localização predefinida alterada para {name}.",
                "success",
                name=loc.name,
            )
            return redirect(url_for("config.index"))

        if action == "delete_location":
            loc_id = request.form.get("location_id", type=int)
            loc = Location.query.get_or_404(loc_id)
            if loc.user_id != current_user.id:
                abort(403)
            if current_user.default_location_id == loc.id:
                current_user.default_location_id = None
            db.session.delete(loc)
            db.session.commit()
            flash_i18n("config_location_deleted", "Localização eliminada com sucesso.", "success")
            return redirect(url_for("config.index"))

        global_updates: dict[str, str | None] = {}
        validation_errors: list[tuple[str, dict[str, object]] | str] = []

        # As definições globais só podem ser alteradas por administradores.
        if is_admin:
            global_updates, global_errors = _validate_global_config_form()
            validation_errors.extend(global_errors)

        # Adição de nova localização geográfica com validação de coordenadas e fuso IANA
        loc_name = request.form.get("loc_name", "").strip()
        new_loc_data = None
        if loc_name:
            latitude = safe_float(request.form.get("lat"), 0.0)
            longitude = safe_float(request.form.get("lon"), 0.0)
            elevation = safe_float(request.form.get("elev"), 0.0)
            tz_raw = (
                request.form.get("loc_timezone") or request.form.get("timezone") or ""
            ).strip()
            try:
                location_timezone = validate_timezone_name(tz_raw)
            except ValueError:
                validation_errors.append(("config_timezone_invalid", {"tz": tz_raw}))
                location_timezone = None
            if not -90.0 <= latitude <= 90.0:
                validation_errors.append(("config_location_lat_invalid", {}))
            if not -180.0 <= longitude <= 180.0:
                validation_errors.append(("config_location_lon_invalid", {}))
            if not -500.0 <= elevation <= 10000.0:
                validation_errors.append(("config_location_elev_invalid", {}))
            if location_timezone:
                new_loc_data = {
                    "name": loc_name,
                    "latitude": latitude,
                    "longitude": longitude,
                    "elevation": elevation,
                    "timezone": location_timezone,
                }

        if validation_errors:
            # Itens traduzíveis (chave, vars) e mensagens de caminhos em PT.
            _flash_validation_errors(validation_errors)
            return redirect(url_for("config.index"))

        # Validação e atualização dos dados de perfil do utilizador
        new_username = (
            request.form.get("username", current_user.username).strip() or current_user.username
        )
        new_email = request.form.get("email", current_user.email).strip() or current_user.email
        if (
            len(new_username) < 3
            or len(new_username) > 64
            or not re.match(r"^[a-zA-Z0-9_.-]+$", new_username)
        ):
            flash_i18n(
                "auth_username_invalid",
                "Nome de utilizador inválido (use 3 a 64 caracteres alfanuméricos, '.', '_' ou '-').",
                "danger",
            )
            return redirect(url_for("config.index"))

        if not re.match(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$", new_email):
            flash_i18n("auth_email_invalid", "Endereço de e-mail inválido.", "danger")
            return redirect(url_for("config.index"))

        if (
            new_username != current_user.username
            and User.query.filter(User.username == new_username, User.id != current_user.id).first()
        ):
            flash_i18n("auth_username_taken", "Nome de utilizador já em uso.", "danger")
            return redirect(url_for("config.index"))

        if (
            new_email != current_user.email
            and User.query.filter(User.email == new_email, User.id != current_user.id).first()
        ):
            flash_i18n(
                "config_email_registered_other",
                "E-mail já registado noutro perfil.",
                "danger",
            )
            return redirect(url_for("config.index"))

        telescopius_url = request.form.get(
            "telescopius_url", current_user.telescopius_base_url or "https://telescopius.com"
        ).strip()
        if telescopius_url:
            parsed_tele = urlsplit(telescopius_url)
            if parsed_tele.scheme not in {"http", "https"} or not parsed_tele.netloc:
                flash_i18n(
                    "config_telescopius_url_invalid",
                    "URL do Telescopius inválido. Utilize http:// ou https://.",
                    "danger",
                )
                return redirect(url_for("config.index"))

        current_user.username = new_username
        current_user.email = new_email

        # Gestão e validação do upload do avatar
        avatar_file = request.files.get("avatar")
        if avatar_file and avatar_file.filename:
            safe_name = f"user_{current_user.id}_{secure_filename(avatar_file.filename)}"
            ext = Path(safe_name).suffix.lower()
            if ext not in ALLOWED_AVATAR_EXTENSIONS:
                flash_i18n(
                    "config_avatar_invalid_format",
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
                        logger.debug(
                            "Não foi possível remover o avatar anterior %s.",
                            old_avatar_path,
                            exc_info=True,
                        )

                avatar_filepath = avatar_dir / safe_name
                avatar_file.save(avatar_filepath)
                current_user.avatar_filename = safe_name

        # Alteração de palavra-passe com validação da palavra-passe atual e política
        new_password = request.form.get("new_password")
        if new_password:
            current_password = request.form.get("current_password")
            if not current_password or not current_user.check_password(current_password):
                flash_i18n(
                    "config_current_password_wrong",
                    "A palavra-passe atual está incorreta. As alterações não foram gravadas.",
                    "danger",
                )
                return redirect(url_for("config.index"))
            pw_violations = validate_password_policy_items(
                new_password, username=new_username, email=new_email
            )
            if pw_violations:
                for key, params in pw_violations:
                    flash_i18n(key, password_policy_message(key, params), "danger", **params)
                return redirect(url_for("config.index"))
            current_user.set_password(new_password)

        # Atualização segura da chave da API do Astrometry.net
        new_key_input = request.form.get("astrometry_key", "").strip()
        masked_current = AstrometrySettingsService.mask_key(current_user.astrometry_api_key)
        # Se for diferente do valor mascarado e não vazio, atualiza com a nova chave cifrada
        if new_key_input and new_key_input != masked_current and "*" not in new_key_input:
            current_user.astrometry_api_key = new_key_input

        current_user.telescopius_base_url = telescopius_url or current_user.telescopius_base_url

        if is_admin:
            for key, value in global_updates.items():
                update_app_config(key, value)

        if new_loc_data:
            new_loc = Location(user_id=current_user.id, **new_loc_data)
            db.session.add(new_loc)
            db.session.commit()
            current_user.default_location_id = new_loc.id

        db.session.commit()
        flash_i18n("config_updated", "Configurações atualizadas com sucesso.", "success")
        return redirect(url_for("config.index"))

    locations = Location.query.filter_by(user_id=current_user.id).all()
    configs = {c.key: c.value for c in SystemSetting.query.all()} if is_admin else {}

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
    key = current_user.astrometry_api_key or get_runtime_config("ASTROMETRY_API_KEY")
    if not key:
        return (
            jsonify(
                {
                    "success": False,
                    "message": "Nenhuma chave de API configurada para testar.",
                    "error_key": "config_test_no_key",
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
                    "error_key": "config_test_no_internet",
                }
            ),
            503,
        )

    valid, msg = AstrometrySettingsService.test_connection(key)
    return jsonify({"success": valid, "message": msg})


@config_bp.route("/avatar/<path:filename>")
@login_required
def serve_avatar(filename: str):
    """Serve o ficheiro de avatar apenas ao próprio utilizador proprietário."""
    requested_name = Path(filename).name
    if (
        not requested_name
        or requested_name != filename
        or not current_user.avatar_filename
        or current_user.avatar_filename != requested_name
    ):
        abort(403)
    avatar_dir = Path(current_app.root_path).parent / "uploads" / "avatars"
    return send_from_directory(avatar_dir, requested_name)


def _parse_optional_float(raw: str | None) -> float | None:
    """Converte um campo de formulário para float; devolve ``None`` se vazio ou inválido.

    Aceita separador decimal vírgula (conveniência de teclado europeu).
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


# Categorias sugeridas no formulário (lista aberta — o utilizador pode escrever outra).
CATALOG_SUGGESTED_CATEGORIES = [
    "DSO",
    "Galáxia",
    "Nebulosa",
    "Cúmulo Globular",
    "Cúmulo Aberto",
    "Estrela",
    "Planeta",
]


def _validate_catalog_form(
    existing: CelestialObject | None,
) -> tuple[dict | None, list[tuple[str, dict[str, object]]]]:
    """Valida os campos do formulário do catálogo e devolve ``(dados, erros)``.

    ``dados`` contém apenas os campos a persistir (magnitude/tamanho podem ser
    ``None``); se houver erros, ``dados`` é ``None`` e ``erros`` lista itens
    ``(chave i18n, variáveis)`` traduzíveis via ``_flash_validation_errors``.
    """
    errors: list[tuple[str, dict[str, object]]] = []

    name = request.form.get("name", "").strip()
    if not name or len(name) > 128:
        errors.append(("config_catalog_name_required", {}))
    else:
        duplicate_query = CelestialObject.query.filter(
            func.lower(CelestialObject.name) == name.lower()
        )
        if existing is not None:
            duplicate_query = duplicate_query.filter(CelestialObject.id != existing.id)
        if duplicate_query.first() is not None:
            errors.append(("config_catalog_name_duplicate", {"name": name}))

    ra = _parse_optional_float(request.form.get("ra"))
    if ra is None:
        errors.append(("config_catalog_ra_required", {}))
    elif not 0.0 <= ra < 24.0:
        errors.append(("config_catalog_ra_range", {}))

    dec = _parse_optional_float(request.form.get("dec"))
    if dec is None:
        errors.append(("config_catalog_dec_required", {}))
    elif not -90.0 <= dec <= 90.0:
        errors.append(("config_catalog_dec_range", {}))

    magnitude = _parse_optional_float(request.form.get("magnitude"))
    magnitude_raw = (request.form.get("magnitude") or "").strip()
    if magnitude_raw and magnitude is None:
        errors.append(("config_catalog_magnitude_numeric", {}))
    elif magnitude is not None and not -30.0 <= magnitude <= 30.0:
        errors.append(("config_catalog_magnitude_range", {}))

    size_arcmin = _parse_optional_float(request.form.get("size_arcmin"))
    size_raw = (request.form.get("size_arcmin") or "").strip()
    if size_raw and size_arcmin is None:
        errors.append(("config_catalog_size_numeric", {}))
    elif size_arcmin is not None and size_arcmin < 0.0:
        errors.append(("config_catalog_size_negative", {}))

    category = request.form.get("category", "").strip() or "DSO"
    if len(category) > 64:
        errors.append(("config_catalog_category_max", {}))

    description = request.form.get("description", "").strip()
    if len(description) > 2000:
        errors.append(("config_catalog_description_max", {}))

    if errors:
        return None, errors

    return (
        {
            "name": name,
            "ra": ra,
            "dec": dec,
            "category": category,
            "description": description or None,
            "magnitude": magnitude,
            "size_arcmin": size_arcmin,
        },
        [],
    )


@config_bp.route("/catalog", methods=["GET", "POST"])
@login_required
@admin_required
def catalog():
    """CRUD do catálogo dinâmico de objetos celestes (apenas administradores).

    Lista, criação, edição e remoção de alvos em ``celestial_objects``; o
    planeador e o painel "Esta Noite" refletem automaticamente as alterações.
    """
    if request.method == "POST":
        action = request.form.get("action")
        if action not in ("create", "update", "delete"):
            abort(400)
        object_id = request.form.get("object_id", type=int)

        if action == "delete":
            obj = CelestialObject.query.get_or_404(object_id)
            deleted_name = obj.name
            db.session.delete(obj)
            db.session.commit()
            flash_i18n(
                "config_catalog_target_deleted",
                "Alvo '{name}' removido do catálogo.",
                "success",
                name=deleted_name,
            )
            return redirect(url_for("config.catalog"))

        if action == "update":
            obj = CelestialObject.query.get_or_404(object_id)
            data, errors = _validate_catalog_form(obj)
            if errors or data is None:
                _flash_validation_errors(errors)
                # Mantém o formulário preenchido na vista de edição.
                return redirect(url_for("config.catalog", edit=obj.id))
            for field, value in data.items():
                setattr(obj, field, value)
            db.session.commit()
            flash_i18n(
                "config_catalog_target_updated",
                "Alvo '{name}' atualizado no catálogo.",
                "success",
                name=obj.name,
            )
            return redirect(url_for("config.catalog"))

        # create
        data, errors = _validate_catalog_form(None)
        if errors or data is None:
            _flash_validation_errors(errors)
            return redirect(url_for("config.catalog"))

        db.session.add(CelestialObject(**data))
        db.session.commit()
        flash_i18n(
            "config_catalog_target_created",
            "Alvo '{name}' criado no catálogo.",
            "success",
            name=data["name"],
        )
        return redirect(url_for("config.catalog"))

    # GET: lista com pesquisa opcional e pré-preenchimento para edição (?edit=<id>)
    search_query = request.args.get("q", "").strip()
    query = CelestialObject.query
    if search_query:
        pattern = f"%{search_query}%"
        query = query.filter(
            or_(
                CelestialObject.name.ilike(pattern),
                CelestialObject.category.ilike(pattern),
            )
        )
    objects = query.order_by(func.lower(CelestialObject.name)).all()

    edit_obj = None
    edit_id = request.args.get("edit", type=int)
    if edit_id:
        edit_obj = CelestialObject.query.get(edit_id)

    return render_template(
        "config/catalog.html",
        objects=objects,
        edit_obj=edit_obj,
        search_query=search_query,
        suggested_categories=CATALOG_SUGGESTED_CATEGORIES,
    )
