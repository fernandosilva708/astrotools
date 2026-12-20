# SPDX-License-Identifier: GPL-2.0-only
import threading
from pathlib import Path

from flask import (
    Blueprint,
    abort,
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

from app import db, get_runtime_config
from app.gallery.ingest import ingest_seestar_folder, unique_destination_path
from app.models import GalleryImage, Observation, PlateSolveAttempt
from app.utils import get_gallery_upload_dir, validate_directory_setting

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".fits", ".fit", ".gif", ".webp"}

gallery_bp = Blueprint("gallery", __name__)

# Estado global simples para monitorizar a ingestão protegido por Lock
ingest_lock = threading.Lock()
ingest_status = {"running": False, "last_count": 0}


def get_ingest_status():
    """Retorna uma cópia thread-safe do estado de ingestão."""
    with ingest_lock:
        return dict(ingest_status)


def run_ingest_task(app_context, path, user_id):
    """Tarefa em segundo plano para importar imagens do Seestar."""
    with app_context:
        try:
            count = ingest_seestar_folder(path, user_id, limit=50)
            with ingest_lock:
                ingest_status["last_count"] = count
        except Exception:
            with ingest_lock:
                ingest_status["last_count"] = -1
        finally:
            with ingest_lock:
                ingest_status["running"] = False


def _remove_image_file(image: GalleryImage) -> None:
    """Remove o ficheiro físico de uma imagem apenas se estiver na pasta de uploads."""
    try:
        upload_dir = get_gallery_upload_dir().resolve()
        candidates = [Path(image.filepath)]
        if not Path(image.filepath).is_absolute():
            candidates.append(upload_dir / Path(image.filepath).name)
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved.is_relative_to(upload_dir) and resolved.is_file():
                resolved.unlink()
                return
    except (OSError, ValueError):
        pass


@gallery_bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    if request.method == "POST":
        action = request.form.get("action")
        image_ids = request.form.getlist("image_ids")

        if not image_ids:
            flash("Nenhuma imagem selecionada.", "warning")
            return redirect(url_for("gallery.index"))

        if action == "delete":
            for img_id in image_ids:
                image = GalleryImage.query.get(img_id)
                if image and image.user_id == current_user.id:
                    _remove_image_file(image)
                    db.session.delete(image)
            db.session.commit()
            flash("Imagens eliminadas.", "success")

        elif action == "associate":
            obs_id = request.form.get("observation_id")
            if obs_id:
                images = GalleryImage.query.filter(
                    GalleryImage.id.in_(image_ids), GalleryImage.user_id == current_user.id
                ).all()
                for img in images:
                    img.observation_id = obs_id
                db.session.commit()
                flash("Imagens associadas à observação.", "success")

        return redirect(url_for("gallery.index"))

    page = request.args.get("page", 1, type=int)
    query = request.args.get("q", "").strip()
    solved_filter = request.args.get("solved", "").strip()
    backup_filter = request.args.get("backup", "").strip()
    target_filter = request.args.get("target", "").strip()
    per_page = 12

    base_query = GalleryImage.query.filter_by(user_id=current_user.id)

    if query:
        search = f"%{query}%"
        base_query = base_query.filter(
            (GalleryImage.title.ilike(search))
            | (GalleryImage.filename.ilike(search))
            | (GalleryImage.target_name.ilike(search))
        )

    if solved_filter == "yes":
        base_query = base_query.filter_by(plate_solved=True)
    elif solved_filter == "no":
        base_query = base_query.filter_by(plate_solved=False)

    if backup_filter == "yes":
        base_query = base_query.filter_by(backup_status=True)
    elif backup_filter == "no":
        base_query = base_query.filter_by(backup_status=False)

    if target_filter:
        base_query = base_query.filter(GalleryImage.target_name.ilike(target_filter))

    pagination = base_query.order_by(GalleryImage.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    images = pagination.items
    observations = (
        Observation.query.filter_by(user_id=current_user.id)
        .order_by(Observation.observed_at.desc())
        .all()
    )

    # Obter lista de targets únicos
    targets_query = (
        db.session.query(GalleryImage.target_name)
        .filter(
            GalleryImage.user_id == current_user.id,
            GalleryImage.target_name.isnot(None),
            GalleryImage.target_name != "",
        )
        .distinct()
        .all()
    )
    targets = [t[0] for t in targets_query]

    return render_template(
        "gallery/index.html",
        images=images,
        pagination=pagination,
        search_query=query,
        solved_filter=solved_filter,
        backup_filter=backup_filter,
        target_filter=target_filter,
        targets=targets,
        observations=observations,
        ingest_status=ingest_status,
    )


@gallery_bp.route("/image/<int:image_id>")
@login_required
def serve_image(image_id: int):
    """Serve o ficheiro de uma imagem apenas ao respectivo proprietário."""
    image = GalleryImage.query.get_or_404(image_id)
    if image.user_id != current_user.id:
        abort(403)
    upload_dir = get_gallery_upload_dir()
    filename = Path(image.filepath).name or image.filename
    return send_from_directory(upload_dir, filename)


@gallery_bp.route("/upload", methods=["GET", "POST"])
@login_required
def upload():
    """Permite o carregamento manual de novas astrofotografias."""
    if request.method == "POST":
        file = request.files.get("image")
        if not file or not file.filename:
            flash("Nenhum ficheiro selecionado.", "warning")
            return redirect(request.url)

        safe_name = secure_filename(file.filename)
        ext = Path(safe_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            flash("Extensão de ficheiro não permitida.", "danger")
            return redirect(request.url)

        filepath: Path | None = None
        try:
            upload_dir = get_gallery_upload_dir()
            filepath = unique_destination_path(upload_dir, safe_name)
            file.save(filepath)
            image = GalleryImage(
                filename=filepath.name,
                title=request.form.get("title") or filepath.name,
                description=request.form.get("description", ""),
                filepath=str(filepath),
                user_id=current_user.id,
            )
            db.session.add(image)
            db.session.commit()
        except Exception:
            db.session.rollback()
            if filepath is not None:
                filepath.unlink(missing_ok=True)
            raise

        flash("Imagem carregada com sucesso.", "success")
        return redirect(url_for("gallery.index"))
    return render_template("gallery/upload.html")


@gallery_bp.route("/ingest", methods=["POST"])
@login_required
def ingest():
    """Inicia a importação em segundo plano de imagens de uma pasta Seestar."""
    with ingest_lock:
        if ingest_status["running"]:
            flash("Já existe uma importação em curso.", "warning")
            return redirect(url_for("gallery.index"))

        seestar_path = get_runtime_config("SEESTAR_IMPORT_PATH", "") or ""
        if not seestar_path:
            flash("O caminho de importação do Seestar não está configurado.", "danger")
            return redirect(url_for("gallery.index"))

        try:
            seestar_path = validate_directory_setting(
                seestar_path, "Caminho de importação do Seestar"
            )
        except ValueError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("gallery.index"))

        ingest_status["running"] = True
        ingest_status["last_count"] = 0

    thread = threading.Thread(
        target=run_ingest_task, args=(current_app.app_context(), seestar_path, current_user.id)
    )
    thread.start()

    flash("Importação de imagens iniciada em segundo plano (limite: 50 imagens).", "info")
    return redirect(url_for("gallery.index"))


@gallery_bp.route("/details/<int:image_id>", methods=["GET", "POST"])
@login_required
def details(image_id):
    """Apresenta e permite editar os detalhes de uma imagem própria."""
    image = GalleryImage.query.get_or_404(image_id)
    if image.user_id != current_user.id:
        abort(403)

    if request.method == "POST":
        image.title = request.form.get("title", image.title)
        image.description = request.form.get("description", image.description)
        image.target_name = request.form.get("target_name", image.target_name)
        db.session.commit()
        flash("Detalhes atualizados com sucesso.", "success")
        return redirect(url_for("gallery.details", image_id=image.id))

    attempts = image.plate_solve_attempts.order_by(PlateSolveAttempt.started_at.desc()).all()
    return render_template("gallery/details.html", image=image, attempts=attempts)


@gallery_bp.route("/delete/<int:image_id>", methods=["POST"])
@login_required
def delete(image_id):
    """Elimina uma imagem da base de dados e do sistema de ficheiros."""
    image = GalleryImage.query.get_or_404(image_id)
    if image.user_id != current_user.id:
        abort(403)

    _remove_image_file(image)
    db.session.delete(image)
    db.session.commit()
    flash("Imagem eliminada com sucesso.", "success")
    return redirect(url_for("gallery.index"))
