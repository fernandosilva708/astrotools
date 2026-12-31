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

Após cada cópia verificada é aplicada a **política de retenção**: os snapshots
antigos do remoto são podados, mantendo apenas os mais recentes (``DB_BACKUP_KEEP``,
configurável em ``/config``, predefinição 30; ``0`` desliga a poda). Só são
removidos ficheiros com o padrão de nome deste módulo — qualquer outro ficheiro
da pasta ``backups`` é intocado.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import subprocess
from datetime import datetime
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

# Chave de configuração de retenção (quantos snapshots manter no remoto).
DB_BACKUP_KEEP_SETTING = "DB_BACKUP_KEEP"
# Predefinição: 30 snapshots (~30 dias de cópias diárias) antes da poda.
DB_BACKUP_KEEP_DEFAULT = 30
# Nomes que contam para a retenção: astrotools-AAAAMMDD-HHMMSS.db.
_SNAPSHOT_NAME_RE = re.compile(r"^astrotools-\d{8}-\d{6}\.db$")


class SnapshotListError(RuntimeError):
    """A listagem dos snapshots remotos falhou (lsjson indisponível/erro)."""


def list_remote_snapshots(remote: str) -> list[dict[str, Any]]:
    """Lista os snapshots da base de dados guardados no remoto.

    Devolve uma lista ``[{name, size, modified}]`` ordenada do mais recente
    para o mais antigo. Só inclui ficheiros com o padrão de nome de snapshot
    deste módulo; falhas de lsjson levantam ``SnapshotListError`` (a rota
    traduz o erro para o cliente em vez de rebentar).
    """
    dest = database_backup_dest(remote)
    cmd = ["rclone", "lsjson", dest, "--max-depth", "1", "--retries", "3"]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=RCLONE_SUBPROCESS_TIMEOUT_S
        )
    except subprocess.TimeoutExpired as exc:
        raise SnapshotListError("lsjson excedeu o tempo limite.") from exc
    if result.returncode != 0:
        raise SnapshotListError(f"lsjson falhou (código {result.returncode}).")
    try:
        entries = json.loads(result.stdout or "[]")
    except ValueError as exc:
        raise SnapshotListError("lsjson devolveu JSON inválido.") from exc

    snapshots: list[tuple[str, datetime]] = _parse_snapshot_entries(entries)
    # Reunir com o tamanho e a data de modificação reportados pelo rclone.
    by_name = {
        e.get("Name"): e for e in entries if isinstance(e, dict) and isinstance(e.get("Name"), str)
    }
    detailed: list[dict[str, Any]] = []
    for name, stamp in snapshots:
        raw = by_name.get(name) or {}
        modified = str(raw.get("ModTime") or "")
        detailed.append(
            {
                "name": name,
                "size": raw.get("Size"),
                # ModTime é ISO-8601; apresentar até aos segundos (sem Z/ns).
                "modified": modified[:19].replace("T", " "),
                "stamp": stamp,
            }
        )
    # Ordenar do mais recente para o mais antigo pelo timestamp do nome
    # (fonte de verdade da cronologia; ModTime pode faltar em backends velhos).
    detailed.sort(key=lambda item: item["stamp"], reverse=True)
    for item in detailed:
        del item["stamp"]
    return detailed


def _get_keep_count() -> int:
    """Número de snapshots remotos a manter após a poda (1 ou mais).

    Valor inválido/ausente recorre à predefinição; um valor 0 ou negativo é
    interpretado como "manter todos" (retenção desativada) para nunca apagar
    por engano o único ponto de recuperação.
    """
    raw = get_runtime_config(DB_BACKUP_KEEP_SETTING, DB_BACKUP_KEEP_DEFAULT)
    try:
        keep = int(str(raw).strip())
    except (TypeError, ValueError):
        return DB_BACKUP_KEEP_DEFAULT
    return keep if keep >= 1 else 0


def _parse_snapshot_entries(entries: list[Any]) -> list[tuple[str, datetime]]:
    """Extrai ``(nome, timestamp)`` dos snapshots válidos listados pelo lsjson.

    Ignora entradas que não sejam ficheiros com o padrão de nome
    ``astrotools-AAAAMMDD-HHMMSS.db`` — o remoto pode conter outros ficheiros
    na mesma pasta e estes nunca são tocados pela poda.
    """
    snapshots: list[tuple[str, datetime]] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("IsDir"):
            continue
        name = entry.get("Name")
        if not isinstance(name, str) or not _SNAPSHOT_NAME_RE.match(name):
            continue
        try:
            stamp = datetime.strptime(name[len("astrotools-") : -len(".db")], "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        snapshots.append((name, stamp))
    return snapshots


def _delete_remote_snapshot(dest: str, name: str) -> bool:
    """Elimina um snapshot concreto do remoto (``rclone deletefile``)."""
    cmd = ["rclone", "deletefile", f"{dest}/{name}", "--retries", "3"]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=RCLONE_SUBPROCESS_TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        logger_sync.error("deletefile de %s excedeu o tempo limite.", name)
        return False
    if result.returncode != 0:
        logger_sync.error(
            "deletefile de %s falhou (código %s): %s",
            name,
            result.returncode,
            result.stderr[:300],
        )
        return False
    return True


def prune_old_snapshots(
    remote: str, keep: int | None = None, *, actor: str = "cli"
) -> tuple[int, int]:
    """Poda os snapshots antigos do remoto, mantendo apenas os mais recentes.

    Devolve ``(mantidos, removidos)``. Só remove ficheiros cujo nome segue o
    padrão de snapshot deste módulo; qualquer outro ficheiro da pasta é
    intocado. Falhas de listagem ou de eliminação são registadas no log e a
    poda continua com os restantes — nunca interrompe a cópia que a antecedeu.
    """
    if keep is None:
        keep = _get_keep_count()
    if keep == 0:
        # Retenção desativada (0 ou negativo na configuração): não apagar nada.
        return 0, 0
    dest = database_backup_dest(remote)
    cmd = ["rclone", "lsjson", dest, "--max-depth", "1", "--retries", "3"]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=RCLONE_SUBPROCESS_TIMEOUT_S
        )
    except subprocess.TimeoutExpired:
        logger_sync.error("lsjson da poda de snapshots excedeu o tempo limite.")
        return 0, 0
    if result.returncode != 0:
        logger_sync.error(
            "lsjson da poda falhou (código %s): %s", result.returncode, result.stderr[:300]
        )
        return 0, 0
    try:
        entries = json.loads(result.stdout or "[]")
    except ValueError:
        logger_sync.error("lsjson da poda devolveu JSON inválido.")
        return 0, 0

    snapshots = sorted(_parse_snapshot_entries(entries), key=lambda item: item[1])
    if len(snapshots) <= keep:
        return len(snapshots), 0

    removed = 0
    for name, _stamp in snapshots[: len(snapshots) - keep]:
        if _delete_remote_snapshot(dest, name):
            removed += 1
            logger_sync.info("Snapshot antigo removido do remoto: %s", name)
    if removed:
        from app.utils import audit_action

        audit_action(
            "backup_prune_snapshots",
            actor=actor,
            count=removed,
            reason=f"política de retenção keep={keep}",
        )
    return keep, removed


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
                # Retenção: após confirmar o snapshot novo, poda os antigos
                # mantendo apenas os mais recentes (nunca apaga o que acabou
                # de ser verificado).
                kept, removed = prune_old_snapshots(remote, actor=triggered_by)
                if removed:
                    summary += (
                        f" Retenção: {removed} snapshot(s) antigo(s) removido(s)"
                        f" ({kept} mantido(s) no remoto)."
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


def verify_sqlite_integrity(path: Path) -> bool:
    """Confirma que ``path`` é uma base SQLite íntegra (PRAGMA integrity_check)."""
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            return bool(row and row[0] == "ok")
    except sqlite3.Error:
        return False


def download_snapshot(snapshot_name: str, dest_dir: Path) -> Path:
    """Descarrega e verifica um snapshot remoto para ``dest_dir``.

    Aceita apenas nomes no padrão ``astrotools-AAAAMMDD-HHMMSS.db`` (nunca
    aceita caminhos arbitrários), confirma o tamanho via ``rclone lsjson`` e
    a integridade SQLite antes de devolver o caminho local. Levanta
    ``ValueError`` ou ``RuntimeError`` em caso de falha — o chamador (CLI)
    decide como abortar com segurança.
    """
    if not isinstance(snapshot_name, str) or not _SNAPSHOT_NAME_RE.fullmatch(snapshot_name):
        raise ValueError("Nome de snapshot inválido.")
    remote = (get_runtime_config("RCLONE_REMOTE", "") or "").strip()
    if not remote:
        raise RuntimeError("RCLONE_REMOTE não está configurado.")
    dest = database_backup_dest(remote)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    # Tamanho esperado no remoto (verificação independente do returncode).
    ls = subprocess.run(
        ["rclone", "lsjson", f"{dest}/{snapshot_name}", "--retries", "3"],
        capture_output=True,
        text=True,
        timeout=RCLONE_SUBPROCESS_TIMEOUT_S,
    )
    if ls.returncode != 0:
        raise RuntimeError(f"lsjson do snapshot falhou: {(ls.stderr or '').strip()[:300]}")
    try:
        entries = json.loads(ls.stdout or "[]")
    except ValueError as exc:
        raise RuntimeError("lsjson do snapshot devolveu JSON inválido.") from exc
    expected_size = None
    for entry in entries:
        if isinstance(entry, dict) and entry.get("Name") == snapshot_name:
            expected_size = entry.get("Size")
            break
    if expected_size is None:
        raise RuntimeError(f"Snapshot {snapshot_name} não encontrado no remoto.")

    cmd = ["rclone", "copy", f"{dest}/{snapshot_name}", str(dest_dir), "--retries", "3"]
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=RCLONE_SUBPROCESS_TIMEOUT_S
    )
    if result.returncode != 0:
        raise RuntimeError(f"rclone copy do snapshot falhou: {(result.stderr or '').strip()[:300]}")

    local = dest_dir / snapshot_name
    if not local.is_file() or local.stat().st_size != expected_size:
        raise RuntimeError("Tamanho do snapshot descarregado diverge do remoto.")
    if not verify_sqlite_integrity(local):
        raise RuntimeError("O snapshot descarregado falhou a verificação de integridade SQLite.")
    return local
