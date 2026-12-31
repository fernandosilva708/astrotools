# SPDX-License-Identifier: GPL-2.0-only
"""Tarefas de manutenção periódica da base de dados (housekeeping).

Mantém o footprint do SQLite contido no cartão SD da Raspberry Pi, evitando
crescimento indefinido de tabelas de suporte:

* ``external_cache`` — entradas de cache expiradas (meteorologia, efemérides,
  estado do healthcheck);
* ``rate_limit_events`` — eventos antigos do limitador de força bruta (a
  ligação SQLite do limitador é independente da do SQLAlchemy);
* ``backup_sessions`` — sessões de backup terminadas há mais de N dias;
* ``background_jobs`` — estado/locks de jobs terminados há mais de N dias,
  preservando os registos singleton de estado (``rclone_backup``,
  ``backup_database``, ``gallery_ingest``, ``seestar_*``) e qualquer job
  ainda em execução.

Todas as operações são idempotentes, usam lotes curtos com commit por lote e
podem correr com a aplicação em execução. O ponto de entrada operacional é
``scripts/maintenance.py`` (com timer systemd semanal em
``systemd/astrotools-maintenance.timer``).
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import text

from app import db
from app.jobs import ExternalCacheService, utc_now_naive
from app.models import BackgroundJob, BackupSession, ExternalCache
from app.security import rate_limiter

logger = logging.getLogger(__name__)

# Retenções predefinidas (dias). Os eventos de rate limit só são úteis
# durante a janela de minutos; 7 dias é mais que suficiente para auditoria.
DEFAULT_RATE_LIMIT_RETENTION_DAYS = 7
DEFAULT_SESSION_RETENTION_DAYS = 180
DEFAULT_JOB_RETENTION_DAYS = 90

# Lote de eliminação para não manter transações longas nem carregar milhares
# de chaves/ids em memória de uma vez (mesma preocupação do backup em lotes).
DEFAULT_BATCH_LIMIT = 500


def _batched_delete(model: type, *filters: Any, batch_limit: int) -> int:
    """Apaga linhas de ``model`` que satisfazem ``filters`` em lotes por id.

    Cada lote é confirmado com commit próprio; devolve o total apagado.
    """
    total = 0
    while True:
        ids = [
            row[0] for row in db.session.query(model.id).filter(*filters).limit(batch_limit).all()
        ]
        if not ids:
            break
        deleted = (
            db.session.query(model).filter(model.id.in_(ids)).delete(synchronize_session=False)
        )
        db.session.commit()
        total += int(deleted or 0)
        if len(ids) < batch_limit:
            break
    return total


def prune_expired_cache(*, dry_run: bool = False, batch_limit: int = DEFAULT_BATCH_LIMIT) -> int:
    """Remove (ou conta, em ``dry_run``) as entradas expiradas da cache."""
    expired = ExternalCache.expires_at <= utc_now_naive()
    if dry_run:
        return int(ExternalCache.query.filter(expired).count())
    return ExternalCacheService.prune_expired(batch_limit=batch_limit)


def prune_rate_limit_events(
    *, retention_days: int = DEFAULT_RATE_LIMIT_RETENTION_DAYS, dry_run: bool = False
) -> int:
    """Remove (ou conta) eventos de rate limit mais antigos que a retenção."""
    if retention_days <= 0:
        return 0
    age_seconds = retention_days * 86400
    if dry_run:
        conn = getattr(rate_limiter, "_db_conn", None)
        if conn is not None:
            cutoff = time.time() - age_seconds
            cursor = conn.execute("SELECT COUNT(*) FROM rate_limit_events WHERE ts <= ?", (cutoff,))
            return int(cursor.fetchone()[0])
        # Caminho em memória do limitador (testes/dev sem BD em ficheiro).
        cutoff = time.monotonic() - age_seconds
        return sum(
            1
            for bucket in rate_limiter._events.values()
            for timestamp in bucket
            if timestamp <= cutoff
        )
    return rate_limiter.prune_events(age_seconds)


def prune_old_sessions(
    *,
    retention_days: int = DEFAULT_SESSION_RETENTION_DAYS,
    dry_run: bool = False,
    batch_limit: int = DEFAULT_BATCH_LIMIT,
) -> int:
    """Remove sessões de backup *terminadas* antigas (running nunca é tocado)."""
    if retention_days <= 0:
        return 0
    cutoff = utc_now_naive() - timedelta(days=retention_days)
    filters = (
        BackupSession.finished_at.isnot(None),
        BackupSession.finished_at < cutoff,
    )
    if dry_run:
        return int(BackupSession.query.filter(*filters).count())
    return _batched_delete(BackupSession, *filters, batch_limit=batch_limit)


def prune_finished_jobs(
    *,
    retention_days: int = DEFAULT_JOB_RETENTION_DAYS,
    dry_run: bool = False,
    batch_limit: int = DEFAULT_BATCH_LIMIT,
) -> int:
    """Remove jobs terminados antigos, preservando singletons e activos.

    Os locks/estado singleton (``rclone_backup``, ``backup_database``,
    ``gallery_ingest``, ``seestar_usb``, ``seestar_wifi``) não têm ``:`` na
    chave; os jobs por recurso (``plate_solve:<image_id>``) é que se acumulam
    por imagem. O filtro em ``resource_key LIKE '%:%'`` preserva os primeiros.
    """
    if retention_days <= 0:
        return 0
    cutoff = utc_now_naive() - timedelta(days=retention_days)
    filters = (
        BackgroundJob.running.is_(False),
        BackgroundJob.finished_at.isnot(None),
        BackgroundJob.finished_at < cutoff,
        BackgroundJob.resource_key.like("%:%"),
    )
    if dry_run:
        return int(BackgroundJob.query.filter(*filters).count())
    return _batched_delete(BackgroundJob, *filters, batch_limit=batch_limit)


def checkpoint_wal(*, truncate: bool = True) -> dict[str, Any]:
    """Executa ``PRAGMA wal_checkpoint`` para consolidar o WAL no BD principal.

    Best-effort: bases em memória ou sistemas sem WAL devolvem resultado sem
    efeito; uma falha não deve impedir a manutenção.
    """
    pragma = "PRAGMA wal_checkpoint(TRUNCATE)" if truncate else "PRAGMA wal_checkpoint(PASSIVE)"
    try:
        with db.engine.connect() as conn:
            row = conn.execute(text(pragma)).fetchone()
            conn.commit()
        return {"ok": True, "wal": tuple(row) if row is not None else None}
    except Exception as exc:  # noqa: BLE001 - fronteira de manutenção
        db.session.rollback()
        logger.warning("wal_checkpoint falhou: %s", exc)
        return {"ok": False, "error": type(exc).__name__}


def vacuum_database() -> bool:
    """Reclama espaço livre no ficheiro SQLite (operação pesada; uso manual).

    O ``VACUUM`` não pode correr dentro de uma transação, pelo que a ligação
    é colocada em modo autocommit. Em bases ``:memory:`` é uma operação sem
    efeito prático.
    """
    try:
        with db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("VACUUM"))
        return True
    except Exception:  # noqa: BLE001 - comando operacional
        logger.exception("VACUUM da base de dados falhou")
        return False


def run_maintenance(
    *,
    cache: bool = True,
    rate_limits: bool = True,
    sessions: bool = True,
    jobs: bool = True,
    rate_days: int = DEFAULT_RATE_LIMIT_RETENTION_DAYS,
    session_days: int = DEFAULT_SESSION_RETENTION_DAYS,
    job_days: int = DEFAULT_JOB_RETENTION_DAYS,
    batch_limit: int = DEFAULT_BATCH_LIMIT,
    dry_run: bool = False,
    checkpoint: bool = True,
) -> dict[str, Any]:
    """Executa o conjunto de purgas selecionado e o checkpoint WAL final.

    Devolve um relatório ``{"dry_run", "deleted", "checkpoint"}``; em
    ``dry_run`` nada é escrito e o checkpoint é ignorado.
    """
    deleted: dict[str, int] = {}
    if cache:
        deleted["external_cache"] = prune_expired_cache(dry_run=dry_run, batch_limit=batch_limit)
    if rate_limits:
        deleted["rate_limit_events"] = prune_rate_limit_events(
            retention_days=rate_days, dry_run=dry_run
        )
    if sessions:
        deleted["backup_sessions"] = prune_old_sessions(
            retention_days=session_days, dry_run=dry_run, batch_limit=batch_limit
        )
    if jobs:
        deleted["background_jobs"] = prune_finished_jobs(
            retention_days=job_days, dry_run=dry_run, batch_limit=batch_limit
        )

    wal_result: dict[str, Any] | None = None
    if checkpoint and not dry_run:
        wal_result = checkpoint_wal()

    report = {"dry_run": dry_run, "deleted": deleted, "checkpoint": wal_result}
    logger.info("Manutenção da BD concluída: %s", report)
    return report
