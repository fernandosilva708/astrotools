# SPDX-License-Identifier: GPL-2.0-only
import csv
import io
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path

from flask import (
    Blueprint,
    Response,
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
from sqlalchemy import func
from werkzeug.utils import secure_filename

from app import db, get_runtime_config
from app.astrometry.solver import schedule_auto_solve
from app.decorators import admin_required
from app.ephemeris.moon import moon_altaz_at, moon_phase_at, moon_rise_set_at
from app.ephemeris.target import target_altitude_at
from app.gallery.ingest import (
    extract_image_metadata,
    ingest_seestar_folder,
    unique_destination_path,
)
from app.gallery.register import (
    check_gallery_consistency,
    mark_backed_up_missing_as_purged,
    register_existing_images,
)
from app.gallery.stats import collect_gallery_stats
from app.gallery.thumbs import ensure_thumbnail, thumbnail_path_for
from app.jobs import BackgroundJobService
from app.models import GalleryImage, Observation, PlateSolveAttempt
from app.timezone_utils import format_hm_local, get_user_timezone, to_local_time
from app.utils import (
    LocationService,
    audit_action,
    flash_i18n,
    format_exposure,
    get_gallery_upload_dir,
    validate_directory_setting,
)
from app.weather.history import fetch_observation_weather

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".fits", ".fit", ".gif", ".webp"}

logger = logging.getLogger(__name__)
gallery_bp = Blueprint("gallery", __name__)

INGEST_JOB_KEY = "gallery_ingest"
# Limite de imagens por lote de importação Seestar (mencionado na flash de confirmação).
INGEST_BATCH_LIMIT = 50

# Espelho em memória mantido para compatibilidade com testes de concorrência
ingest_lock = threading.Lock()
ingest_status = {"running": False, "last_count": 0}


def get_ingest_status():
    """Retorna o estado atual da ingestão a partir da tabela partilhada ``background_jobs``."""
    with ingest_lock:
        snapshot = dict(ingest_status)
    return BackgroundJobService.get_status(
        INGEST_JOB_KEY, default_result="Nenhuma importação efetuada.", fallback=snapshot
    )


def run_ingest_task(app_context, path, user_id):
    """Tarefa em segundo plano para importar imagens do Seestar."""
    with app_context:
        final_status = "completed"
        final_count = 0
        final_result = "Importação concluída."
        try:
            imported_ids: list[int] = []
            final_count = ingest_seestar_folder(
                path, user_id, limit=INGEST_BATCH_LIMIT, collect_ids=imported_ids
            )
            final_result = f"Sucesso: {final_count} imagens importadas."
            with ingest_lock:
                ingest_status["last_count"] = final_count
            # Plate solving automático (não reverte a importação em caso de falha).
            if current_app.config.get("AUTO_SOLVE_AFTER_INGEST", True):
                schedule_auto_solve(current_app, imported_ids)
        except Exception as exc:
            logger.exception("Erro na importação da galeria")
            final_status = "failed"
            final_count = -1
            final_result = f"Erro na importação: {type(exc).__name__}"
            with ingest_lock:
                ingest_status["last_count"] = -1
        finally:
            with ingest_lock:
                ingest_status["running"] = False
            BackgroundJobService.finish(
                INGEST_JOB_KEY,
                status=final_status,
                last_result=final_result,
                last_count=final_count,
            )


def _backfill_image_metadata(image: GalleryImage) -> None:
    """Preenche metadados técnicos em falta numa imagem já importada.

    Imagens importadas antes da extração de EXIF (ou cujos metadados não
    foram lidos) têm os campos técnicos a ``NULL``. Quando a página de
    detalhes é aberta, extraímos os dados do ficheiro original — FITS ou
    EXIF — e guardamos na base de dados para as visitas seguintes.
    """
    missing = (
        image.target_name is None
        or image.exposure_time is None
        or image.gain is None
        or image.captured_at is None
    )
    if not missing:
        return

    filepath = Path(image.filepath)
    if not filepath.is_absolute():
        filepath = get_gallery_upload_dir() / filepath.name
    if not filepath.is_file():
        return

    try:
        metadata = extract_image_metadata(str(filepath))
    except Exception:
        logger.warning("Falha ao extrair metadados de %s", filepath)
        return

    updated = False
    if image.target_name is None and metadata.get("target_name"):
        image.target_name = metadata["target_name"]
        updated = True
    if image.exposure_time is None and metadata.get("exposure_time") is not None:
        image.exposure_time = metadata["exposure_time"]
        updated = True
    if image.gain is None and metadata.get("gain") is not None:
        image.gain = metadata["gain"]
        updated = True
    if image.captured_at is None and metadata.get("captured_at") is not None:
        image.captured_at = metadata["captured_at"]
        updated = True

    if updated:
        db.session.commit()
        logger.info("Metadados técnicos preenchidos para a imagem %s", image.id)


def _remove_image_file(image: GalleryImage) -> None:
    """Remove o ficheiro físico de uma imagem apenas se estiver na pasta de uploads."""
    try:
        upload_dir = get_gallery_upload_dir().resolve()
        # Remove também a miniatura em cache (evita órfãos ao eliminar a imagem).
        try:
            thumb = thumbnail_path_for(upload_dir, image.id)
            if thumb.is_file():
                thumb.unlink()
        except (OSError, ValueError):
            pass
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


def _parse_gallery_filters(args) -> dict:
    """Extrai os filtros da galeria dos parâmetros de um request.

    Partilhado entre o índice (que filtra a lista) e a página de detalhes
    (que reinterpreta os mesmos filtros para calcular a vizinhança
    anterior/seguinte sem sair do contexto visto pelo utilizador).
    """
    obs_raw = args.get("obs", "")
    try:
        obs_filter = int(obs_raw) if obs_raw not in ("", None) else None
    except (TypeError, ValueError):
        obs_filter = None
    # Ordenação: por omissão a mais recente primeiro (data de upload); o valor
    # "captured" ordena pela data de captura (com recorreção à de upload).
    sort = (args.get("sort") or "").strip()
    if sort != "captured":
        sort = ""
    return {
        "q": (args.get("q") or "").strip(),
        "solved": (args.get("solved") or "").strip(),
        "backup": (args.get("backup") or "").strip(),
        "target": (args.get("target") or "").strip(),
        "obs": obs_filter,
        "sort": sort,
    }


def _gallery_order_key(filters: dict):
    """Expressão SQL da chave de ordenação da galeria (ambos descendentes).

    ``captured`` usa ``coalesce(captured_at, created_at)`` para que as imagens
    sem data de captura (importações antigas) caiam na data de upload, mantendo
    a ordem total e a coerência com a navegação anterior/seguinte.
    """
    if filters.get("sort") == "captured":
        return func.coalesce(GalleryImage.captured_at, GalleryImage.created_at)
    return GalleryImage.created_at


def _apply_gallery_filters(base_query, filters: dict):
    """Aplica os filtros da galeria a uma query de ``GalleryImage``."""
    if filters.get("obs") is not None:
        base_query = base_query.filter(GalleryImage.observation_id == filters["obs"])

    query = filters.get("q")
    if query:
        search = f"%{query}%"
        base_query = base_query.filter(
            (GalleryImage.title.ilike(search))
            | (GalleryImage.filename.ilike(search))
            | (GalleryImage.target_name.ilike(search))
        )

    solved = filters.get("solved")
    if solved == "yes":
        base_query = base_query.filter_by(plate_solved=True)
    elif solved == "no":
        base_query = base_query.filter_by(plate_solved=False)

    backup = filters.get("backup")
    if backup == "yes":
        base_query = base_query.filter_by(backup_status=True)
    elif backup == "no":
        base_query = base_query.filter_by(backup_status=False)

    target = filters.get("target")
    if target:
        base_query = base_query.filter(GalleryImage.target_name.ilike(target))

    return base_query


def _gallery_nav_context(image: GalleryImage, filters: dict):
    """Calcula a imagem anterior e seguinte à ``image`` dentro dos filtros.

    A ordem é a mesma do índice (chave de ordenação descendente — ``created_at``
    ou ``coalesce(captured_at, created_at)`` — com o ``id`` como desempate
    estável). Devolve ``(prev, next)`` — cada um é uma ``GalleryImage`` ou
    ``None`` nos extremos. As consultas são limitadas a uma linha, pelo custo é
    constante mesmo em galerias grandes.
    """
    base = _apply_gallery_filters(GalleryImage.query.filter_by(user_id=image.user_id), filters)
    key = _gallery_order_key(filters)
    # Valor da chave na imagem actual (coalesce reflectido em Python: sem data
    # de captura a chave é a data de upload, igual ao SQL).
    if filters.get("sort") == "captured":
        image_key = image.captured_at or image.created_at
    else:
        image_key = image.created_at
    # "Anterior" (nav_prev) = o vizinho mais recente na lista descendente:
    # o menor par (chave, id) estritamente maior que o actual.
    # "Seguinte" (nav_next) = o vizinho mais antigo: o maior par
    # estritamente menor. O desempate por id torna a ordem total e coerente
    # com o índice.
    prev = (
        base.filter(
            db.or_(
                key > image_key,
                db.and_(key == image_key, GalleryImage.id > image.id),
            )
        )
        .order_by(key.asc(), GalleryImage.id.asc())
        .limit(1)
        .first()
    )
    next_img = (
        base.filter(
            db.or_(
                key < image_key,
                db.and_(key == image_key, GalleryImage.id < image.id),
            )
        )
        .order_by(key.desc(), GalleryImage.id.desc())
        .limit(1)
        .first()
    )
    return prev, next_img


@gallery_bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    if request.method == "POST":
        action = request.form.get("action")
        image_ids = request.form.getlist("image_ids")

        if not image_ids:
            flash_i18n("gallery_no_images_selected", "Nenhuma imagem selecionada.", "warning")
            return redirect(url_for("gallery.index"))

        if action == "delete":
            # Query única (id.in_) em vez de uma consulta por imagem — mesmo
            # padrão dos ramos associate/update abaixo.
            images = GalleryImage.query.filter(
                GalleryImage.id.in_(image_ids), GalleryImage.user_id == current_user.id
            ).all()
            for image in images:
                _remove_image_file(image)
                db.session.delete(image)
            db.session.commit()
            audit_action(
                "gallery_bulk_delete",
                actor=current_user.username,
                count=len(images),
                reason="eliminação em lote pelo utilizador",
            )
            flash_i18n("gallery_images_deleted", "Imagens eliminadas.", "success")

        elif action == "associate":
            obs_id = request.form.get("observation_id", type=int)
            if not obs_id:
                # Sem observação seleccionada o botão enviaria o formulário e a
                # acção seria um no-op silencioso — aviso o utilizador.
                flash_i18n(
                    "gallery_no_observation_selected",
                    "Selecione uma observação para associar as imagens.",
                    "warning",
                )
                return redirect(url_for("gallery.index"))
            obs = Observation.query.get_or_404(obs_id)
            if obs.user_id != current_user.id:
                abort(403)
            images = GalleryImage.query.filter(
                GalleryImage.id.in_(image_ids), GalleryImage.user_id == current_user.id
            ).all()
            for img in images:
                img.observation_id = obs.id
            db.session.commit()
            flash_i18n("gallery_images_associated", "Imagens associadas à observação.", "success")

        elif action == "update":
            # Edição de metadados em lote: apenas os campos preenchidos no
            # formulário são aplicados às imagens seleccionadas do utilizador.
            title = request.form.get("title", "").strip()
            target = request.form.get("target_name", "").strip()
            description = request.form.get("description", "").strip()
            if not (title or target or description):
                flash_i18n(
                    "gallery_no_edit_fields",
                    "Nenhum campo de edição preenchido.",
                    "warning",
                )
                return redirect(url_for("gallery.index"))

            images = GalleryImage.query.filter(
                GalleryImage.id.in_(image_ids), GalleryImage.user_id == current_user.id
            ).all()
            for img in images:
                if title:
                    img.title = title
                if target:
                    img.target_name = target
                if description:
                    img.description = description
            db.session.commit()
            flash_i18n(
                "gallery_metadata_updated",
                "Metadados actualizados em {count} imagem(ns).",
                "success",
                count=len(images),
            )

        return redirect(url_for("gallery.index"))

    page = request.args.get("page", 1, type=int)
    filters = _parse_gallery_filters(request.args)
    query = filters["q"]
    solved_filter = filters["solved"]
    backup_filter = filters["backup"]
    target_filter = filters["target"]
    obs_filter = filters["obs"]
    sort_filter = filters["sort"]
    per_page = 12

    # Ordem descendente com desempate por id (ordem total estável, coerente
    # com a navegação anterior/seguinte da página de detalhes).
    base_query = _apply_gallery_filters(
        GalleryImage.query.filter_by(user_id=current_user.id), filters
    ).order_by(_gallery_order_key(filters).desc(), GalleryImage.id.desc())

    pagination = base_query.paginate(page=page, per_page=per_page, error_out=False)
    images = pagination.items
    # Apenas as colunas necessárias ao dropdown de associação (evita carregar
    # ``notes`` e o resto da linha em todas as visitas à página — o Raspberry
    # Pi beneficia com listas de observações longas).
    observations = (
        db.session.query(Observation.id, Observation.target, Observation.observed_at)
        .filter(Observation.user_id == current_user.id)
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
        obs_filter=obs_filter,
        sort_filter=sort_filter,
        targets=targets,
        observations=observations,
        ingest_status=get_ingest_status(),
    )


@gallery_bp.route("/export.csv")
@login_required
def export_csv():
    """Exporta a galeria do utilizador em formato CSV.

    Respeita os mesmos filtros activos do índice (pesquisa, resolvidas,
    backup, alvo, observação e ordenação), para que "Exportar CSV" exporte
    o que o utilizador vê e não a galeria completa. As datas são convertidas
    para o fuso horário local do utilizador; RA/Dec em graus decimais.
    """
    user_tz = get_user_timezone(current_user)
    filters = _parse_gallery_filters(request.args)
    base_query = _apply_gallery_filters(
        GalleryImage.query.filter_by(user_id=current_user.id), filters
    ).order_by(_gallery_order_key(filters).desc(), GalleryImage.id.desc())
    images = base_query.all()

    # Alvo das observações associadas, numa única consulta (evita o N+1 de
    # ``img.observation.target`` por linha).
    obs_ids = {img.observation_id for img in images if img.observation_id}
    obs_targets: dict[int, str] = {}
    if obs_ids:
        rows = (
            Observation.query.filter(Observation.id.in_(obs_ids))
            .with_entities(Observation.id, Observation.target)
            .all()
        )
        obs_targets = dict(rows)

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "Data",
            "Ficheiro",
            "Título",
            "Alvo",
            "RA",
            "Dec",
            "Exposição (s)",
            "Ganho",
            "Resolvida",
            "Cópia de Segurança",
            "Observação",
        ]
    )
    for img in images:
        # Data preferencial: captura (DATE-OBS do FITS) com recorreção à de
        # upload — coerente com a ordenação "captured" da galeria.
        moment = img.captured_at or img.created_at
        local_dt = to_local_time(moment, user_tz) if moment else None
        writer.writerow(
            [
                local_dt.strftime("%Y-%m-%d %H:%M") if local_dt else "",
                img.filename,
                img.title or "",
                img.target_name or "",
                img.ra if img.ra is not None else "",
                img.dec if img.dec is not None else "",
                img.exposure_time if img.exposure_time is not None else "",
                img.gain if img.gain is not None else "",
                "Sim" if img.plate_solved else "Não",
                "Sim" if img.backup_status else "Não",
                obs_targets.get(img.observation_id, "") if img.observation_id else "",
            ]
        )

    response = Response(buffer.getvalue(), mimetype="text/csv; charset=utf-8")
    response.headers["Content-Disposition"] = (
        f"attachment; filename=galeria_{datetime.now(UTC).strftime('%Y%m%d')}.csv"
    )
    return response


@gallery_bp.route("/stats")
@login_required
def stats():
    """Página de estatísticas da galeria: totais e gráficos por mês/alvo.

    Os cartões são pintados no servidor (funcionam sem JavaScript); os
    gráficos são desenhados por ``gallery_stats.js`` a partir de
    ``/gallery/stats.json``.
    """
    stats_data = collect_gallery_stats(current_user.id, get_user_timezone(current_user))
    return render_template(
        "gallery/stats.html",
        stats=stats_data,
        exposure_label=format_exposure(stats_data["total_exposure_seconds"]),
    )


@gallery_bp.route("/stats.json")
@login_required
def stats_json():
    """Dados das estatísticas da galeria em JSON, consumidos pelos gráficos."""
    stats_data = collect_gallery_stats(current_user.id, get_user_timezone(current_user))
    return jsonify(stats_data)


@gallery_bp.route("/consistency")
@login_required
@admin_required
def consistency():
    """Relatório de consistência disco↔BD da pasta da galeria (só administração).

    Deteta ficheiros de imagem no disco sem registo na BD (invisíveis na
    galeria e fora do pipeline de backup) e registos cujo ficheiro já não
    existe. O relatório é apenas informativo: a acção de registo é um POST
    explícito (``consistency_register``).
    """
    try:
        report = check_gallery_consistency()
    except FileNotFoundError as exc:
        flash_i18n(
            "gallery_consistency_folder_missing",
            "Pasta da galeria não encontrada: {path}",
            "danger",
            path=exc,
        )
        return redirect(url_for("gallery.index"))
    return render_template("gallery/consistency.html", report=report)


@gallery_bp.route("/consistency/register", methods=["POST"])
@login_required
@admin_required
def consistency_register():
    """Regista na galeria os ficheiros de imagem ainda não indexados (POST explícito)."""
    try:
        summary = register_existing_images(user_id=current_user.id)
    except (FileNotFoundError, ValueError) as exc:
        flash_i18n(
            "gallery_consistency_register_failed",
            "Não foi possível registar os ficheiros: {error}",
            "danger",
            error=exc,
        )
        return redirect(url_for("gallery.consistency"))
    flash_i18n(
        "gallery_consistency_registered",
        "{count} imagem(ns) registada(s) na galeria.",
        "success",
        count=summary["registered"],
    )
    return redirect(url_for("gallery.consistency"))


@gallery_bp.route("/consistency/repair", methods=["POST"])
@login_required
@admin_required
def consistency_repair():
    """Marca registos sem ficheiro local cujo backup remoto foi verificado."""
    count = mark_backed_up_missing_as_purged()
    flash_i18n(
        "gallery_consistency_repaired",
        "{count} registo(s) verificado(s) no remoto marcado(s) como no backup.",
        "success",
        count=count,
    )
    return redirect(url_for("gallery.consistency"))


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


@gallery_bp.route("/thumb/<int:image_id>")
@login_required
def serve_thumb(image_id: int):
    """Serve a pré-visualização no browser: miniatura JPEG para FITS/TIFF.

    Formatos nativos do browser (JPEG/PNG/GIF/WebP) — e falhas na geração da
    miniatura — caem para o ficheiro original. Quando o original já não
    existe (ex.: purge local após backup) e não há miniatura em cache, é
    servido um placeholder estático em vez de um 404/imagem partida.
    """
    image = GalleryImage.query.get_or_404(image_id)
    if image.user_id != current_user.id:
        abort(403)
    upload_dir = get_gallery_upload_dir()
    thumb = ensure_thumbnail(image, upload_dir)
    if thumb is not None and thumb.is_file():
        return send_from_directory(thumb.parent, thumb.name, mimetype="image/jpeg")
    filename = Path(image.filepath).name or image.filename
    original = upload_dir / filename
    if original.is_file():
        return send_from_directory(upload_dir, filename)
    # Placeholder estático da aplicação (os stubs tipam static_folder como
    # opcional; o fallback "static" resolve na root_path do Flask).
    return send_from_directory(current_app.static_folder or "static", "img/no-preview.jpg")


@gallery_bp.route("/upload", methods=["GET", "POST"])
@login_required
def upload():
    """Permite o carregamento manual de novas astrofotografias."""
    if request.method == "POST":
        file = request.files.get("image")
        if not file or not file.filename:
            flash_i18n("gallery_no_file_selected", "Nenhum ficheiro selecionado.", "warning")
            return redirect(request.url)

        safe_name = secure_filename(file.filename)
        ext = Path(safe_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            flash_i18n("gallery_ext_not_allowed", "Extensão de ficheiro não permitida.", "danger")
            return redirect(request.url)

        filepath: Path | None = None
        try:
            upload_dir = get_gallery_upload_dir()
            filepath = unique_destination_path(upload_dir, safe_name)
            file.save(filepath)

            # Extrair metadados técnicos do ficheiro carregado (FITS ou EXIF)
            metadata = extract_image_metadata(str(filepath))
            captured_at = metadata.get("captured_at")
            if captured_at is None:
                captured_at = datetime.now(UTC).replace(tzinfo=None)

            image = GalleryImage(
                filename=filepath.name,
                title=request.form.get("title") or filepath.name,
                description=request.form.get("description", ""),
                filepath=str(filepath),
                user_id=current_user.id,
                target_name=metadata.get("target_name"),
                exposure_time=metadata.get("exposure_time"),
                gain=metadata.get("gain"),
                captured_at=captured_at,
            )
            db.session.add(image)
            db.session.commit()
        except Exception:
            db.session.rollback()
            if filepath is not None:
                filepath.unlink(missing_ok=True)
            raise

        # Plate solving automático (não bloqueia nem reverte o upload em caso de falha).
        if current_app.config.get("AUTO_SOLVE_AFTER_INGEST", True):
            schedule_auto_solve(current_app, [image.id])

        flash_i18n("gallery_image_uploaded", "Imagem carregada com sucesso.", "success")
        return redirect(url_for("gallery.index"))
    return render_template("gallery/upload.html")


@gallery_bp.route("/ingest", methods=["POST"])
@login_required
def ingest():
    """Inicia a importação em segundo plano de imagens de uma pasta Seestar."""
    seestar_path = get_runtime_config("SEESTAR_IMPORT_PATH", "") or ""
    if not seestar_path:
        flash_i18n(
            "gallery_seestar_path_not_configured",
            "O caminho de importação do Seestar não está configurado.",
            "danger",
        )
        return redirect(url_for("gallery.index"))

    try:
        seestar_path = validate_directory_setting(seestar_path, "Caminho de importação do Seestar")
    except ValueError as exc:
        # Mensagem de validação dinâmica (caminho inválido) — mantida em PT.
        flash(str(exc), "danger")
        return redirect(url_for("gallery.index"))

    job = BackgroundJobService.acquire(
        job_type="gallery_ingest",
        resource_key=INGEST_JOB_KEY,
        user_id=current_user.id,
        initial_result="A importar imagens...",
    )
    if job is None:
        flash_i18n("gallery_ingest_in_progress", "Já existe uma importação em curso.", "warning")
        return redirect(url_for("gallery.index"))

    with ingest_lock:
        ingest_status["running"] = True
        ingest_status["last_count"] = 0

    thread = threading.Thread(
        target=run_ingest_task, args=(current_app.app_context(), seestar_path, current_user.id)
    )
    thread.daemon = True
    thread.start()

    flash_i18n(
        "gallery_ingest_started",
        "Importação de imagens iniciada em segundo plano (limite: {limit} imagens).",
        "info",
        limit=INGEST_BATCH_LIMIT,
    )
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
        flash_i18n("gallery_details_updated", "Detalhes atualizados com sucesso.", "success")
        return redirect(url_for("gallery.details", image_id=image.id))

    # Preencher retroativamente metadados técnicos em falta (importações antigas)
    _backfill_image_metadata(image)

    attempts = image.plate_solve_attempts.order_by(PlateSolveAttempt.started_at.desc()).all()
    # Última resolução bem sucedida: fornece escala, orientação e campo
    latest_success = next((att for att in attempts if att.status == "SUCESSO"), None)
    # O ficheiro original pode já ter sido purgado localmente após backup
    # verificado: nesse esconder o download (a pré-visualização em cache
    # mantém-se visível através de /gallery/thumb/).
    upload_dir = get_gallery_upload_dir()
    source = Path(str(image.filepath))
    if not source.is_absolute():
        source = upload_dir / source.name
    original_available = source.is_file()
    # Observação associada (se existir): permite o link inverso imagem → diário.
    # Só se mostra quando a observação pertence ao utilizador actual.
    observation = None
    if image.observation_id is not None:
        linked_obs = db.session.get(Observation, image.observation_id)
        if linked_obs is not None and linked_obs.user_id == current_user.id:
            observation = linked_obs
    # Navegação anterior/seguinte dentro do mesmo contexto de filtros do
    # índice (o índice passa os filtros no link; sem eles, navega por todas
    # as imagens do utilizador). Os filtros vazios são retirados para os
    # links do template não levarem parâmetros inúteis.
    nav_filters = _parse_gallery_filters(request.args)
    prev_image, next_image = _gallery_nav_context(image, nav_filters)
    nav_context = {k: v for k, v in nav_filters.items() if v not in ("", None)}
    # Fase da Lua no instante da captura (metadado DATE-OBS do FITS): ajuda a
    # avaliar contaminação céu pela Lua em sessões antigas. Degradação
    # graciosa: sem data de captura ou em falha de cálculo, omite a secção.
    moon_info = None
    weather_info = None
    target_info = None
    if image.captured_at is not None:
        try:
            moon_info = moon_phase_at(image.captured_at)
            # Altitude/azimute da Lua no instante da captura (kernel DE440):
            # avalia se a Lua estava acima do horizonte durante a sessão.
            # Degradação graciosa: sem kernel, os campos de posição são
            # omitidos (a fase continua visível, não depende do kernel).
            loc = LocationService.get_current_location()
            pos = moon_altaz_at(
                image.captured_at,
                float(loc.latitude),
                float(loc.longitude),
                float(loc.elevation or 0.0),
            )
            if pos is not None:
                moon_info["altitude"] = f"{pos[0]:.1f}°"
                moon_info["azimuth"] = f"{pos[1]:.1f}°"
                moon_info["up"] = pos[0] > 0
            # Nascer/pôr da Lua nas 24 horas seguintes ao instante da
            # captura (kernel DE440), no fuso da localização do utilizador.
            # Degradação graciosa: sem kernel ou sem cruzamento na janela,
            # os campos ficam de fora e a linha é omitida.
            rise, moon_set = moon_rise_set_at(
                image.captured_at, float(loc.latitude), float(loc.longitude)
            )
            if rise is not None or moon_set is not None:
                local_tz = get_user_timezone(current_user)
                moon_info["rise"] = format_hm_local(rise, local_tz)
                moon_info["set"] = format_hm_local(moon_set, local_tz)
        except Exception:
            logger.warning("Falha ao calcular a fase da Lua da captura.", exc_info=True)
        # Qualidade óptica do instante registado: altitude do alvo e masa de
        # aire a partir das coordenadas guardadas após o plate solving
        # (RA/Dec em graus decimais). Degradação graciosa: sem coordenadas,
        # sem localização ou sem kernel DE440, as linhas são omitidas.
        if image.ra is not None and image.dec is not None:
            try:
                loc = LocationService.get_current_location()
                if loc is not None:
                    result = target_altitude_at(
                        image.captured_at,
                        float(loc.latitude),
                        float(loc.longitude),
                        float(image.ra),
                        float(image.dec),
                    )
                    if result is not None:
                        target_info = {"altitude": f"{result[0]:.1f}°"}
                        # Abaixo do horizonte a masa de aire não tem
                        # significado físico e a linha é omitida.
                        if result[1] is not None:
                            target_info["airmass"] = f"{result[1]:.2f}"
            except Exception:
                logger.warning("Falha ao calcular a altitude do alvo da captura.", exc_info=True)
        # Condições meteorológicas históricas no instante da captura (mesmo
        # módulo partilhado dos detalhes do diário, com cache persistente).
        # Degradação graciosa: sem localização, sem internet ou dados ainda
        # não publicados, a secção fica omitida sem rebentar a página.
        try:
            loc = LocationService.get_current_location()
            if loc is not None:
                weather_info = fetch_observation_weather(
                    image.captured_at, float(loc.latitude), float(loc.longitude)
                )
        except Exception:
            logger.warning("Falha ao obter as condições meteorológicas da captura.", exc_info=True)
    return render_template(
        "gallery/details.html",
        image=image,
        attempts=attempts,
        solve_info=latest_success,
        original_available=original_available,
        observation=observation,
        prev_image=prev_image,
        next_image=next_image,
        nav_filters=nav_context,
        moon_info=moon_info,
        weather_info=weather_info,
        target_info=target_info,
    )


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
    audit_action(
        "gallery_delete",
        actor=current_user.username,
        count=1,
        reason=f"imagem {image.id}",
    )
    flash_i18n("gallery_image_deleted", "Imagem eliminada com sucesso.", "success")
    return redirect(url_for("gallery.index"))


@gallery_bp.route("/unlink/<int:image_id>", methods=["POST"])
@login_required
def unlink(image_id):
    """Desassocia uma imagem da observação do diário (mantém a imagem)."""
    image = GalleryImage.query.get_or_404(image_id)
    if image.user_id != current_user.id:
        abort(403)
    if image.observation_id is None:
        flash_i18n(
            "gallery_not_linked", "Esta imagem não está associada a nenhuma observação.", "warning"
        )
        return redirect(url_for("gallery.details", image_id=image.id))
    image.observation_id = None
    db.session.commit()
    flash_i18n("gallery_image_unlinked", "Imagem desassociada da observação.", "success")
    return redirect(url_for("gallery.details", image_id=image.id))
