# SPDX-License-Identifier: GPL-2.0-only
"""Gestão persistente de tarefas em segundo plano e cache externo com TTL."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from flask import has_app_context
from sqlalchemy import CursorResult, and_, or_, update
from sqlalchemy.exc import IntegrityError

from app import db
from app.models import BackgroundJob, ExternalCache

logger = logging.getLogger(__name__)


def utc_now_naive() -> datetime:
    """Devolve a data/hora actual em UTC sem tzinfo para consistência com SQLite."""
    return datetime.now(UTC).replace(tzinfo=None)


class BackgroundJobService:
    """Coordena locks atómicos e recuperação de stale locks na tabela ``background_jobs``."""

    DEFAULT_STALE_SECONDS = 3600

    @classmethod
    def acquire(
        cls,
        *,
        job_type: str,
        resource_key: str,
        user_id: int | None = None,
        initial_result: str = "Em curso...",
        stale_after_seconds: int = DEFAULT_STALE_SECONDS,
    ) -> BackgroundJob | None:
        """Tenta adquirir atomicamente o lock de execução para ``resource_key``.

        Se existir uma execução anterior bloqueada cujo ``heartbeat_at`` (ou
        ``started_at``) tenha ultrapassado ``stale_after_seconds``, o lock é
        recuperado de forma atómica. Devolve o registo adquirido ou ``None`` se
        a tarefa já estiver activa.
        """
        now = utc_now_naive()
        stale_cutoff = now - timedelta(seconds=stale_after_seconds)
        pid = os.getpid()

        existing = BackgroundJob.query.filter_by(resource_key=resource_key).first()
        if existing is None:
            job = BackgroundJob(
                job_type=job_type,
                resource_key=resource_key,
                status="running",
                running=True,
                user_id=user_id,
                worker_pid=pid,
                last_result=initial_result,
                last_count=0,
                started_at=now,
                heartbeat_at=now,
                finished_at=None,
                updated_at=now,
            )
            db.session.add(job)
            try:
                db.session.commit()
                return job
            except IntegrityError:
                db.session.rollback()

        stmt = (
            update(BackgroundJob)
            .where(
                and_(
                    BackgroundJob.resource_key == resource_key,
                    or_(
                        BackgroundJob.running.is_(False),
                        and_(
                            BackgroundJob.running.is_(True),
                            or_(
                                BackgroundJob.heartbeat_at < stale_cutoff,
                                and_(
                                    BackgroundJob.heartbeat_at.is_(None),
                                    BackgroundJob.started_at < stale_cutoff,
                                ),
                                and_(
                                    BackgroundJob.heartbeat_at.is_(None),
                                    BackgroundJob.started_at.is_(None),
                                ),
                            ),
                        ),
                    ),
                )
            )
            .values(
                job_type=job_type,
                status="running",
                running=True,
                user_id=user_id,
                worker_pid=pid,
                last_result=initial_result,
                started_at=now,
                heartbeat_at=now,
                finished_at=None,
                updated_at=now,
            )
        )
        res = cast(CursorResult[Any], db.session.execute(stmt))
        db.session.commit()
        if res.rowcount != 1:
            return None
        return BackgroundJob.query.filter_by(resource_key=resource_key).first()

    @classmethod
    def update_progress(
        cls,
        resource_key: str,
        *,
        last_result: str | None = None,
        last_count: int | None = None,
    ) -> None:
        """Actualiza o heartbeat e opcionalmente a mensagem de progresso (best-effort)."""
        if not has_app_context():
            return
        now = utc_now_naive()
        values: dict[str, Any] = {"heartbeat_at": now, "updated_at": now}
        if last_result is not None:
            values["last_result"] = last_result[:512]
        if last_count is not None:
            values["last_count"] = last_count
        try:
            res = cast(
                CursorResult[Any],
                db.session.execute(
                    update(BackgroundJob)
                    .where(BackgroundJob.resource_key == resource_key)
                    .values(**values)
                ),
            )
            if res.rowcount:
                db.session.commit()
        except Exception as exc:
            db.session.rollback()
            logger.debug("Falha ao actualizar progresso do job %s: %s", resource_key, exc)

    @classmethod
    def finish(
        cls,
        resource_key: str,
        *,
        job_type: str | None = None,
        status: str = "completed",
        last_result: str | None = None,
        last_count: int | None = None,
        record_last_run: bool = True,
    ) -> None:
        """Liberta o lock da tarefa e persiste o resultado final (fazendo upsert se necessário)."""
        if not has_app_context():
            return
        now = utc_now_naive()
        values: dict[str, Any] = {
            "running": False,
            "status": status,
            "finished_at": now,
            "heartbeat_at": now,
            "updated_at": now,
        }
        if record_last_run:
            values["last_run_at"] = now
        if last_result is not None:
            values["last_result"] = last_result[:512]
        if last_count is not None:
            values["last_count"] = last_count
        try:
            res = cast(
                CursorResult[Any],
                db.session.execute(
                    update(BackgroundJob)
                    .where(BackgroundJob.resource_key == resource_key)
                    .values(**values)
                ),
            )
            if res.rowcount == 0:
                job = BackgroundJob(
                    job_type=job_type or resource_key,
                    resource_key=resource_key,
                    status=status,
                    running=False,
                    worker_pid=os.getpid(),
                    last_result=last_result[:512] if last_result is not None else None,
                    last_count=last_count if last_count is not None else 0,
                    last_run_at=now if record_last_run else None,
                    started_at=now,
                    heartbeat_at=now,
                    finished_at=now,
                    updated_at=now,
                )
                db.session.add(job)
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            logger.warning("Falha ao finalizar job %s na BD: %s", resource_key, exc)

    @classmethod
    def recover_stale_jobs(cls, stale_after_seconds: int = DEFAULT_STALE_SECONDS) -> int:
        """Marca como recuperados quaisquer jobs activos que excederam o TTL do heartbeat."""
        now = utc_now_naive()
        stale_cutoff = now - timedelta(seconds=stale_after_seconds)
        stmt = (
            update(BackgroundJob)
            .where(
                and_(
                    BackgroundJob.running.is_(True),
                    or_(
                        BackgroundJob.heartbeat_at < stale_cutoff,
                        and_(
                            BackgroundJob.heartbeat_at.is_(None),
                            BackgroundJob.started_at < stale_cutoff,
                        ),
                    ),
                )
            )
            .values(
                running=False,
                status="stale_recovered",
                finished_at=now,
                updated_at=now,
                last_result="Execução anterior interrompida e recuperada automaticamente.",
            )
        )
        res = cast(CursorResult[Any], db.session.execute(stmt))
        db.session.commit()
        return int(res.rowcount or 0)

    @classmethod
    def get_status(
        cls,
        resource_key: str,
        *,
        default_result: str,
        stale_after_seconds: int = DEFAULT_STALE_SECONDS,
        fallback: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Devolve um dicionário com o estado actual da tarefa a partir da BD."""
        if not has_app_context():
            return (
                dict(fallback)
                if fallback is not None
                else {
                    "running": False,
                    "status": "idle",
                    "last_result": default_result,
                    "last_run": None,
                    "last_count": 0,
                }
            )
        job = BackgroundJob.query.filter_by(resource_key=resource_key).first()
        if job is None:
            return {
                "running": False,
                "status": "idle",
                "last_result": default_result,
                "last_run": None,
                "last_count": 0,
            }
        if job.running:
            ref_time = job.heartbeat_at or job.started_at
            if ref_time is not None and ref_time < utc_now_naive() - timedelta(
                seconds=stale_after_seconds
            ):
                cls.recover_stale_jobs(stale_after_seconds=stale_after_seconds)
                db.session.refresh(job)
        return {
            "running": bool(job.running),
            "status": job.status,
            "last_result": job.last_result or default_result,
            "last_run": job.last_run_at.strftime("%d/%m/%Y %H:%M:%S") if job.last_run_at else None,
            "last_count": int(job.last_count or 0),
        }


class ExternalCacheService:
    """Cache JSON persistente em SQLite com TTL configurável."""

    @classmethod
    def get(cls, cache_key: str) -> dict[str, Any] | list[Any] | None:
        """Devolve o conteúdo em cache caso ainda não tenha expirado."""
        now = utc_now_naive()
        entry = ExternalCache.query.filter_by(cache_key=cache_key).first()
        if entry is None:
            return None
        if entry.expires_at <= now:
            return None
        try:
            return json.loads(entry.payload)
        except (TypeError, ValueError):
            return None

    @classmethod
    def set(cls, cache_key: str, data: Any, *, ttl_seconds: int) -> None:
        """Guarda ou actualiza um registo em cache com TTL em segundos."""
        now = utc_now_naive()
        expires_at = now + timedelta(seconds=ttl_seconds)
        serialized = json.dumps(data)
        entry = ExternalCache.query.filter_by(cache_key=cache_key).first()
        if entry is None:
            entry = ExternalCache(
                cache_key=cache_key,
                payload=serialized,
                fetched_at=now,
                expires_at=expires_at,
            )
            db.session.add(entry)
        else:
            entry.payload = serialized
            entry.fetched_at = now
            entry.expires_at = expires_at
        db.session.commit()

    @classmethod
    def prune_expired(cls, *, batch_limit: int = 500) -> int:
        """Remove entradas expiradas da cache persistente.

        A cache só deixava de *devolver* as entradas expiradas (o registo
        permanecia na tabela), pelo que a tabela crescia indefinidamente no
        cartão SD. Esta operação é idempotente e segura com a aplicação em
        execução: seleciona chaves expiradas em lotes curtos e apaga cada lote
        com commit próprio, evitando transações longas e picos de memória.
        Devolve o número de linhas removidas.
        """
        if not has_app_context():
            return 0
        total = 0
        cutoff = utc_now_naive()
        while True:
            keys = [
                row[0]
                for row in db.session.query(ExternalCache.cache_key)
                .filter(ExternalCache.expires_at <= cutoff)
                .limit(batch_limit)
                .all()
            ]
            if not keys:
                break
            deleted = (
                db.session.query(ExternalCache)
                .filter(ExternalCache.cache_key.in_(keys))
                .delete(synchronize_session=False)
            )
            db.session.commit()
            total += int(deleted or 0)
            if len(keys) < batch_limit:
                break
        return total
