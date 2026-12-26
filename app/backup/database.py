# SPDX-License-Identifier: GPL-2.0-only
"""Cópia de segurança da base de dados (snapshot coerente + envio verificado).

O pipeline da Fase B só protege as imagens da galeria; o diário de
observações, os utilizadores, as configurações e o histórico de plate solving
vivem na base de dados SQLite no cartão SD do Raspberry Pi. Este módulo fecha
essa lacuna: cria um snapshot coerente da base (API ``backup`` do ``sqlite3``,
segura com a aplicação em execução), envia-o para a pasta ``backups`` do
destino remoto com o mesmo ``rclone copy`` verificado da Fase B e confirma a
cópia no remoto via ``lsjson`` antes de a dar como concluída.

Cada execução fica registada em ``backup_sessions`` (como qualquer sessão do
pipeline) e corre sob um lock próprio — pode acontecer em paralelo com a cópia
da galeria sem competir pelo mesmo recurso. O snapshot local é um artefacto de
transferência: é removido depois de cada execução (o remoto guarda os snapshots
com timestamp UTC, um ponto de recuperação por execução).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from flask import current_app

from app import db, get_runtime_config
from app.backup.sync import (
    RCLONE_SUBPROCESS_TIMEOUT_S,
    _ensure_sync_logger,
    build_rclone_copy_command,
    logger_sync,
)
from app.jobs import BackgroundJobService, utc_now_naive
from app.models import BackupSession

logger = logging.getLogger(__name__)

# Lock próprio: independente do lock da Fase B (uma cópia da base pode correr
# em paralelo com a cópia da galeria sem competir).
DATABASE_BACKUP_JOB_KEY = "backup_database"

# Pasta (relativa ao destino remoto) onde os snapshots da base são guardados.
DATABASE_BACKUP_FOLDER = "backups"


def database_file_path() -> Path:
    """Devolve o caminho do ficheiro SQLite configurado para a aplicação.

    Levanta ``ValueError`` quando a base não é um ficheiro SQLite (por
    exemplo ``:memory:``, usado nos testes): um snapshot de memória não tem
    utilidade como cópia de segurança.
    """
    uri = str(current_app.config.get("SQLALCHEMY_DATABASE_URI", ""))
    if not uri.startswith("sqlite:///"):
        raise ValueError("A cópia da base de dados exige uma base SQLite em ficheiro.")
    path_str = uri[len("sqlite:///") :]
    if not path_str or path_str == ":memory:":
        raise ValueError("A cópia da base de dados exige uma base SQLite em ficheiro.")
    return Path(path_str)


def database_backup_dest(remote: str) -> str:
    """Calcula o destino dos snapshots: pasta ``backups`` irmã do remoto da galeria.

    ``proton:AstroTools/gallery`` → ``proton:AstroTools/backups``;
    ``proton:gallery`` → ``proton:backups``; ``proton:`` → ``proton:backups``.
    Um remoto sem ``:`` não é um destino rclone válido e é devolvido tal qual.
    """
    remote = (remote or "").strip().rstrip("/")
    head, sep, path = remote.partition(":")
    if not sep:
        return remote
    folder = path.strip("/")
    if not folder:
        return f"{head}:{DATABASE_BACKUP_FOLDER}"
    parent = folder.rsplit("/", 1)[0] if "/" in folder else ""
    suffix = f"{parent}/{DATABASE_BACKUP_FOLDER}" if parent else DATABASE_BACKUP_FOLDER
    return f"{head}:{suffix}"


def snapshot_database(dest_dir: Path) -> Path:
    """Cria um snapshot coerente da base em ``dest_dir`` e devolve o caminho.

    Usa a API ``backup`` do ``sqlite3`` (cópia consistente mesmo com a
    aplicação a escrever) e um nome com timestamp UTC para que cada execução
    seja um ponto de recuperação distinto no remoto.
    """
    db_file = database_file_path()
    if not db_file.is_file():
        raise FileNotFoundError(f"Ficheiro da base de dados não encontrado: {db_file}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = utc_now_naive().strftime("%Y%m%d-%H%M%S")
    dest_path = dest_dir / f"astrotools-{stamp}.db"
    source = sqlite3.connect(str(db_file))
    try:
        target = sqlite3.connect(str(dest_path))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    return dest_path


def _verify_snapshot_remote(dest: str, name: str, size: int) -> bool:
    """Confirma no remoto (``rclone lsjson``) que ``name`` existe com o tamanho certo."""
    cmd = ["rclone", "lsjson", dest, "--max-depth", "1", "--retries", "3"]
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=RCLONE_SUBPROCESS_TIMEOUT_S
    )
    if result.returncode != 0:
        logger_sync.error("lsjson falhou (código %s): %s", result.returncode, result.stderr[:500])
        return False

    try:
        entries = json.loads(result.stdout or "[]")
    except ValueError:
        logger_sync.error("lsjson devolveu JSON inválido.")
        return False

    for entry in entries:
        if isinstance(entry, dict) and entry.get("Name") == name:
            remote_size = entry.get("Size")
            if remote_size is not None and remote_size != size:
                logger_sync.warning(
                    "Tamanho divergente no remoto para %s (%s vs %s).",
                    name,
                    remote_size,
                    size,
                )
                return False
            return True
    return False


def run_database_backup(*, triggered_by: str = "ui", user_id: int | None = None) -> dict[str, Any]:
    """Executa a cópia da base de dados sob o lock próprio.

    Devolve um resumo ``{ok, status, result, session_id}``. Se o lock já estiver
    tomado (outro botão ou execução do CLI), devolve ``ok=False`` sem efeitos.
    """
    remote = (get_runtime_config("RCLONE_REMOTE", "") or "").strip()
    if not remote:
        return {
            "ok": False,
            "status": "failed",
            "result": "RCLONE_REMOTE deve estar definido nas configurações.",
            "session_id": None,
        }
    dest = database_backup_dest(remote)

    job = BackgroundJobService.acquire(
        job_type="backup",
        resource_key=DATABASE_BACKUP_JOB_KEY,
        user_id=user_id,
        initial_result="Em curso...",
    )
    if job is None:
        return {
            "ok": False,
            "status": "running",
            "result": "Já existe uma cópia da base de dados em curso.",
            "session_id": None,
        }

    snapshot: Path | None = None
    session = BackupSession(
        status="running",
        triggered_by=triggered_by,
        user_id=user_id,
        remote_dest=dest,
        started_at=utc_now_naive(),
    )
    db.session.add(session)
    db.session.commit()

    verified = 0
    exit_code: int | None = None
    error_sample = ""
    try:
        _ensure_sync_logger()
        snapshot_dir = Path(current_app.instance_path) / "db_backups"
        snapshot = snapshot_database(snapshot_dir)
        session.source_path = str(snapshot)
        session.total_files = 1
        session.total_bytes = snapshot.stat().st_size
        db.session.commit()

        cmd = build_rclone_copy_command(str(snapshot), dest)
        logger_sync.info(
            "Cópia da base iniciada (session=%s, gatilho=%s): %s -> %s",
            session.id,
            triggered_by,
            snapshot,
            dest,
        )
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=RCLONE_SUBPROCESS_TIMEOUT_S,
        )
        exit_code = result.returncode
        if result.returncode == 0:
            verified = 1 if _verify_snapshot_remote(dest, snapshot.name, session.total_bytes) else 0
            if verified:
                session.status = "completed"
                session.copied_files = 1
                session.verified_files = 1
                summary = (
                    f"Sucesso: snapshot da base de dados verificado no "
                    f"remoto ({dest}/{snapshot.name})."
                )
            else:
                # Cópia sem erro mas snapshot não confirmado: estado parcial.
                session.status = "partial"
                error_sample = "Snapshot não encontrado no remoto após a cópia."
                summary = "Cópia concluída mas o snapshot não foi confirmado no remoto."
        else:
            session.status = "failed"
            error_sample = (result.stderr or result.stdout or "")[:2000]
            summary = f"Erro rclone (código {result.returncode})."
            logger_sync.error("rclone copy da base falhou: %s", error_sample[:500])
    except subprocess.TimeoutExpired:
        session.status = "timeout"
        error_sample = f"Timeout excedido ({RCLONE_SUBPROCESS_TIMEOUT_S}s)."
        summary = "Erro: tempo limite da cópia excedido."
    except Exception:
        logger_sync.exception("Falha crítica na cópia da base de dados")
        session.status = "failed"
        error_sample = "Falha interna: consulte os registos do sistema."
        summary = "Falha interna: consulte os registos do sistema."
    finally:
        session.finished_at = utc_now_naive()
        session.rclone_exit_code = exit_code
        session.error_sample = error_sample or None
        db.session.commit()
        # O snapshot é um artefacto de transferência: sai sempre da pasta
        # local (a base viva permanece no disco; o remoto guarda os pontos
        # de recuperação com timestamp).
        if snapshot is not None:
            try:
                snapshot.unlink(missing_ok=True)
            except OSError:
                logger_sync.warning("Não foi possível remover o snapshot local %s.", snapshot)
        BackgroundJobService.finish(
            DATABASE_BACKUP_JOB_KEY,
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
