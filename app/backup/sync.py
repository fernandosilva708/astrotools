# SPDX-License-Identifier: GPL-2.0-only
"""Fase B e C do pipeline de cópia em duas fases (Seestar -> Raspberry Pi -> Cloud).

Fase B: ``run_phase_b`` copia a pasta da galeria para o remoto com ``rclone copy``
(nunca ``rclone sync`` e nunca ``--fast-list``) sob o mesmo lock atómico
(``BackgroundJobService``) usado pelo botão da UI, e verifica cada ficheiro no
remoto via ``rclone lsjson`` antes de o marcar como ``uploaded`` (I1).

Fase C: ``purge_local_uploaded`` elimina apenas ficheiros já verificados no
remoto (``upload_status == 'uploaded'``), nunca originais por confirmar.

O módulo é usado tanto pelos botões da UI (``/backup``) como pelo CLI manual
``scripts/backup-sync.py``, partilhando o mesmo lock atómico e o mesmo registo
``BackupSession``. O acionamento é sempre manual — não há agendador.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from flask import current_app

from app import db, get_runtime_config
from app.jobs import BackgroundJobService, utc_now_naive
from app.models import BackupSession, GalleryImage
from app.utils import resolve_project_path

logger = logging.getLogger(__name__)

# Lock partilhado entre os botões da UI e o CLI manual (mesma resource_key).
BACKUP_JOB_KEY = "rclone_backup"

# Limite duro da subprocesso rclone (a cópia completa pode demorar horas).
RCLONE_SUBPROCESS_TIMEOUT_S = 3600

# Dimensão dos lotes nas varreduras de imagens (verificação remota e purga
# local): em vez de carregar milhares de ORM objects para RAM de uma vez,
# processam-se páginas por cursor de id com commit por lote (Raspberry Pi).
IMAGE_BATCH_SIZE = 200

logger_sync = logging.getLogger("astrotools.backup_sync")


def _ensure_sync_logger() -> Path:
    """Liga um handler rotativo (5 MB x 3) ao logger de sincronização."""
    if not logger_sync.handlers:
        log_dir = Path(current_app.instance_path) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_dir / "backup_sync.log",
            maxBytes=5_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger_sync.addHandler(handler)
        logger_sync.setLevel(logging.INFO)
    return Path(current_app.instance_path) / "logs" / "backup_sync.log"


def build_rclone_copy_command(source: str, dest: str) -> list[str]:
    """Monta o comando ``rclone copy`` seguro da Fase B.

    Regras do plano: nunca ``rclone sync`` (só ``copy``), nunca ``--fast-list``
    (consome RAM desproporcional no Pi), ``--exclude *.part`` para que parciais
    nunca viajem para o remoto (I2), retentions limitadas e estatísticas
    legíveis. Devolve a lista de argv pronta para ``subprocess.run``.
    """
    cmd = [
        "rclone",
        "copy",
        source,
        dest,
        "--transfers",
        "4",
        "--checkers",
        "8",
        "--retries",
        "3",
        "--low-level-retries",
        "2",
        "--timeout",
        "10m",
        "--contimeout",
        "30s",
        "--stats",
        "60s",
        "--stats-one-line",
        "--stats-log-level",
        "NOTICE",
        "--exclude",
        f"*{'.part'}",
    ]
    # Proton Drive: uploads interrompidos deixam "drafts" órfãos que fazem o
    # servidor responder 422 (Code=2500 "already exists") mesmo quando o
    # ficheiro não aparece no listing do rclone (rclone/rclone#9132). Este
    # flag substitui o draft antes do upload. É específico do backend
    # protondrive e só é adicionado quando o nome do remoto o indica — o
    # rclone rejeita flags desconhecidas noutros backends (ex.: CIFS).
    remote_name = dest.split(":", 1)[0].strip().lower()
    if remote_name.startswith("proton"):
        cmd.append("--protondrive-replace-existing-draft=true")
    return cmd


def _resolve_image_path(image: GalleryImage) -> Path | None:
    """Resolve o caminho local de uma imagem, tolerando caminhos relativos."""
    if not image.filepath:
        return None
    candidate = Path(image.filepath).expanduser()
    if not candidate.is_absolute():
        candidate = resolve_project_path(candidate)
    return candidate


def _is_under(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except OSError:
        return False


def mark_uploaded_from_remote(session: BackupSession, source: str, dest: str) -> int:
    """Verifica no remoto (``rclone lsjson``) e marca as imagens confirmadas.

    Só marca como ``uploaded`` (e define ``verified_at``) as imagens cujo nome
    e tamanho aparecem no remoto — nunca confia apenas no ``returncode`` do
    ``rclone copy`` (I1). Devolve o número de imagens verificadas.
    """
    cmd = ["rclone", "lsjson", dest, "--max-depth", "1", "--retries", "3"]
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=RCLONE_SUBPROCESS_TIMEOUT_S
    )
    if result.returncode != 0:
        logger_sync.error("lsjson falhou (código %s): %s", result.returncode, result.stderr[:500])
        return 0

    try:
        entries = json.loads(result.stdout or "[]")
    except ValueError:
        logger_sync.error("lsjson devolveu JSON inválido.")
        return 0

    by_name: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if isinstance(entry, dict) and entry.get("Name"):
            by_name[str(entry["Name"])] = entry

    root = resolve_project_path(source)
    now = utc_now_naive()
    verified = 0
    # Varredura por cursor de id (chaves por páginas): uma galeria com
    # milhares de imagens não é materializada toda em memória. O cursor
    # avança para o id máximo do lote antes do commit (os atributos expiram
    # no commit, mas o id do último já ficou capturado).
    last_id = 0
    while True:
        pending_batch = (
            GalleryImage.query.filter(
                GalleryImage.upload_status == "pending",
                GalleryImage.id > last_id,
            )
            .order_by(GalleryImage.id)
            .limit(IMAGE_BATCH_SIZE)
            .all()
        )
        if not pending_batch:
            break
        last_id = pending_batch[-1].id
        for image in pending_batch:
            path = _resolve_image_path(image)
            if path is None or not _is_under(path, root):
                continue
            entry = by_name.get(path.name)
            if entry is None:
                continue
            remote_size = entry.get("Size")
            local_size = image.file_size
            if local_size is None and path.is_file():
                try:
                    local_size = path.stat().st_size
                except OSError:
                    local_size = None
            if remote_size is not None and local_size is not None and remote_size != local_size:
                logger_sync.warning(
                    "Tamanho divergente no remoto para %s (%s vs %s).",
                    path.name,
                    remote_size,
                    local_size,
                )
                continue
            image.upload_status = "uploaded"
            image.upload_session_id = session.id
            image.remote_path = f"{str(dest).rstrip('/')}/{path.name}"
            image.uploaded_at = now
            image.verified_at = now
            image.backup_status = True
            verified += 1
        db.session.commit()
    return verified


def run_phase_b(*, triggered_by: str = "ui", user_id: int | None = None) -> dict[str, Any]:
    """Executa a Fase B completa sob o lock partilhado.

    Devolve um resumo ``{ok, status, result, session_id}``. Se o lock já estiver
    tomado (outro botão ou execução do CLI), devolve ``ok=False`` sem effectos.
    """
    remote = (get_runtime_config("RCLONE_REMOTE", "") or "").strip()
    source = (get_runtime_config("RCLONE_PATH", "") or "").strip()
    if not remote or not source:
        return {
            "ok": False,
            "status": "failed",
            "result": "RCLONE_REMOTE e RCLONE_PATH devem estar definidos nas configurações.",
            "session_id": None,
        }

    job = BackgroundJobService.acquire(
        job_type="backup",
        resource_key=BACKUP_JOB_KEY,
        user_id=user_id,
        initial_result="Em curso...",
    )
    if job is None:
        return {
            "ok": False,
            "status": "running",
            "result": "Já existe uma cópia de segurança em curso.",
            "session_id": None,
        }

    session = BackupSession(
        status="running",
        triggered_by=triggered_by,
        user_id=user_id,
        source_path=source,
        remote_dest=remote,
        started_at=utc_now_naive(),
    )
    db.session.add(session)
    db.session.commit()

    verified = 0
    exit_code: int | None = None
    error_sample = ""
    try:
        _ensure_sync_logger()
        pending_total = GalleryImage.query.filter_by(upload_status="pending").count()
        session.total_files = pending_total
        cmd = build_rclone_copy_command(source, remote)
        logger_sync.info(
            "Fase B iniciada (session=%s, gatilho=%s): %s", session.id, triggered_by, source
        )
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=RCLONE_SUBPROCESS_TIMEOUT_S,
        )
        exit_code = result.returncode
        if result.returncode == 0:
            verified = mark_uploaded_from_remote(session, source, remote)
            session.status = "completed"
            session.copied_files = verified
            session.verified_files = verified
            summary = f"Sucesso: {verified} imagens verificadas no remoto."
        else:
            session.status = "failed"
            error_sample = (result.stderr or result.stdout or "")[:2000]
            summary = f"Erro rclone (código {result.returncode})."
            logger_sync.error("rclone copy falhou: %s", error_sample[:500])
    except subprocess.TimeoutExpired:
        session.status = "timeout"
        error_sample = f"Timeout excedido ({RCLONE_SUBPROCESS_TIMEOUT_S}s)."
        summary = "Erro: tempo limite da cópia excedido."
    except Exception:
        logger_sync.exception("Falha crítica na Fase B do backup")
        session.status = "failed"
        error_sample = "Falha interna: consulte os registos do sistema."
        summary = "Falha interna: consulte os registos do sistema."
    finally:
        session.finished_at = utc_now_naive()
        session.rclone_exit_code = exit_code
        session.error_sample = error_sample or None
        db.session.commit()
        BackgroundJobService.finish(
            BACKUP_JOB_KEY,
            status=session.status,
            last_result=summary,
            last_count=verified,
            record_last_run=(session.status != "running"),
        )

    return {
        "ok": session.status == "completed",
        "status": session.status,
        "result": summary,
        "session_id": session.id,
    }


def purge_local_uploaded() -> int:
    """Fase C: elimina localmente apenas ficheiros verificados no remoto (I1).

    Só actua sobre ``upload_status == 'uploaded'`` (marcado após verificação
    ``lsjson``). Ficheiros pendentes ou nunca verificados são preservados.
    Devolve o número de ficheiros eliminados.
    """
    now = utc_now_naive()
    removed = 0
    # Mesma paginação por cursor da Fase B: só um lote de imagens uploaded
    # é carregado de cada vez, com commit por lote.
    last_id = 0
    while True:
        images = (
            GalleryImage.query.filter(
                GalleryImage.upload_status == "uploaded",
                GalleryImage.id > last_id,
            )
            .order_by(GalleryImage.id)
            .limit(IMAGE_BATCH_SIZE)
            .all()
        )
        if not images:
            break
        last_id = images[-1].id
        for image in images:
            path = _resolve_image_path(image)
            if path is not None and path.is_file():
                try:
                    path.unlink()
                except OSError as exc:
                    logger_sync.warning("Não foi possível eliminar %s: %s", path, exc)
                    continue
            image.upload_status = "purged"
            image.purged_at = now
            removed += 1
        db.session.commit()
    if removed:
        logger_sync.info("Fase C: %s ficheiros locais eliminados após verificação remota.", removed)
    return removed


def pipeline_status() -> dict[str, Any]:
    """Resumo do pipeline para a UI, ``/backup/status.json`` e cartão de saúde."""
    counts = {"pending": 0, "uploaded": 0, "purged": 0}
    rows = (
        db.session.query(GalleryImage.upload_status, db.func.count(GalleryImage.id))
        .group_by(GalleryImage.upload_status)
        .all()
    )
    for status, total in rows:
        if status in counts:
            counts[status] = int(total)

    last_session = BackupSession.query.order_by(BackupSession.started_at.desc()).first()
    job = BackgroundJobService.get_status(BACKUP_JOB_KEY, default_result="Nenhuma cópia efetuada.")

    disk_free_gb = None
    try:
        root = Path(current_app.instance_path).parent if current_app else Path.cwd()
        disk_free_gb = round(shutil.disk_usage(root).free / 1e9, 1)
    except OSError:
        pass

    return {
        "running": bool(job.get("running")),
        "last_result": job.get("last_result"),
        "last_run": job.get("last_run"),
        "counts": counts,
        "rclone_installed": shutil.which("rclone") is not None,
        "disk_free_gb": disk_free_gb,
        "last_session": (
            {
                "id": last_session.id,
                "status": last_session.status,
                "triggered_by": last_session.triggered_by,
                "started_at": (
                    last_session.started_at.strftime("%d/%m/%Y %H:%M:%S")
                    if last_session.started_at
                    else None
                ),
                "finished_at": (
                    last_session.finished_at.strftime("%d/%m/%Y %H:%M:%S")
                    if last_session.finished_at
                    else None
                ),
                "verified_files": last_session.verified_files,
                "copied_files": last_session.copied_files,
                "total_files": last_session.total_files,
            }
            if last_session is not None
            else None
        ),
    }


# Estados válidos do histórico de sessões (filtro da página /backup).
SESSION_STATUSES = ("running", "completed", "partial", "failed", "timeout")


def list_sessions(page: int = 1, per_page: int = 10, status: str | None = None):
    """Lista paginada de sessões de backup para o histórico em ``/backup``.

    Mais recentes primeiro (desempate por id para ordem estável). ``status``
    filtra por estado semântico quando faz parte de ``SESSION_STATUSES``;
    qualquer outro valor é ignorado (defensivo contra parâmetros malformados).
    Devolve um objeto de paginação do SQLAlchemy (``items``/``pages``/...).
    """
    query = BackupSession.query.order_by(BackupSession.started_at.desc(), BackupSession.id.desc())
    if status in SESSION_STATUSES:
        query = query.filter(BackupSession.status == status)
    return query.paginate(page=page, per_page=per_page, error_out=False)
