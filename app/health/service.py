# SPDX-License-Identifier: GPL-2.0-only
"""Relatório de saúde do servidor AstroTools para o cartão de administração.

Agrega estado de tarefas em segundo plano (``background_jobs``), último backup,
espaço em disco, idade do kernel DE440 e dos TLE da ISS, e tamanho da base de
dados. Nenhum item requer rede: tudo é lido do disco ou da base de dados local.
"""

from __future__ import annotations

import logging
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from flask import current_app

from app.backup.routes import get_backup_status
from app.ephemeris.service import (
    DE440_KERNEL_FILENAME,
    TLE_CACHE_TTL_SECONDS,
    get_ephemeris_data_dir,
)
from app.jobs import BackgroundJobService
from app.models import BackgroundJob
from app.utils import i18n_reason

logger = logging.getLogger(__name__)

# Limiares de alertas do cartão de saúde.
DISK_WARN_PERCENT = 75.0
DISK_CRITICAL_PERCENT = 90.0
TLE_STALE_HOURS = 24.0


def _file_age(path: Path) -> dict[str, Any]:
    """Idade de um ficheiro em relação a agora, tolerante a ausência."""
    try:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    except OSError:
        return {"exists": False, "age_hours": None, "age_days": None}
    age = datetime.now(UTC) - mtime
    return {
        "exists": True,
        "age_hours": round(age.total_seconds() / 3600.0, 1),
        "age_days": round(age.total_seconds() / 86400.0, 1),
    }


def _disk_usage() -> dict[str, Any]:
    """Uso do disco no directório do projecto, em GB e percentagem."""
    root = Path(current_app.instance_path).parent if current_app else Path.cwd()
    try:
        usage = shutil.disk_usage(root)
    except OSError:
        return {"total_gb": None, "used_gb": None, "free_gb": None, "percent": None}
    return {
        "total_gb": round(usage.total / 1e9, 1),
        "used_gb": round(usage.used / 1e9, 1),
        "free_gb": round(usage.free / 1e9, 1),
        "percent": round(usage.used / usage.total * 100.0, 1),
    }


def _database_size() -> dict[str, Any]:
    """Tamanho da base de dados; só aplicável a SQLite (ficheiro local)."""
    uri = current_app.config.get("SQLALCHEMY_DATABASE_URI", "") if current_app else ""
    prefix = "sqlite:///"
    if not uri.startswith(prefix):
        return {"type": "external", "size_mb": None}
    db_path = Path(uri.removeprefix(prefix))
    if not db_path.is_file():
        return {"type": "sqlite", "size_mb": None}
    return {"type": "sqlite", "size_mb": round(db_path.stat().st_size / 1e6, 1)}


def _jobs_snapshot() -> dict[str, Any]:
    """Estado das tarefas em segundo plano, incluindo heartbeats caducados."""
    stale_cutoff = BackgroundJobService.DEFAULT_STALE_SECONDS
    now = datetime.now(UTC).replace(tzinfo=None)
    jobs: list[dict[str, Any]] = []
    stale_running = 0
    for job in BackgroundJob.query.order_by(BackgroundJob.updated_at.desc()).limit(10).all():
        heartbeat_age_s = None
        is_stale = False
        if job.running and job.heartbeat_at is not None:
            heartbeat_age_s = (now - job.heartbeat_at).total_seconds()
            is_stale = heartbeat_age_s > stale_cutoff
            if is_stale:
                stale_running += 1
        jobs.append(
            {
                "job_type": job.job_type,
                "resource_key": job.resource_key,
                "status": job.status,
                "running": job.running,
                "stale": is_stale,
                "last_result": job.last_result,
                "last_run": job.last_run_at.strftime("%d/%m %H:%M") if job.last_run_at else None,
                "heartbeat_age_min": round(heartbeat_age_s / 60.0, 1)
                if heartbeat_age_s is not None
                else None,
            }
        )
    return {"jobs": jobs, "stale_running": stale_running}


# Chaves i18n dos rótulos do semáforo de saúde (corrige o aria-label vazio
# que o cartão de saúde apresentava antes, pois o veredicto não tinha label).
_HEALTH_LABEL_KEYS: dict[str, str] = {
    "green": "health_verdict_green",
    "yellow": "health_verdict_yellow",
    "red": "health_verdict_red",
}

_HEALTH_LABEL_PT: dict[str, str] = {
    "green": "Servidor saudável",
    "yellow": "Servidor com avisos",
    "red": "Servidor com problemas",
}


def _verdict(health: dict[str, Any]) -> dict[str, Any]:
    """Semáforo global do servidor a partir dos sub-relatórios."""
    reasons: list[dict] = []
    level = "green"

    disk = health["disk"]["percent"]
    kernel = health["kernel"]
    tle = health["tle"]

    if disk is not None and disk >= DISK_CRITICAL_PERCENT:
        level = "red"
        reasons.append(
            i18n_reason(
                f"Disco cheio: {disk}% usado.",
                "health_reason_disk_critical",
                percent=disk,
            )
        )
    if not kernel["exists"]:
        level = "red"
        reasons.append(
            i18n_reason(
                "Kernel DE440 em falta — efemérides indisponíveis.",
                "health_reason_kernel_missing",
            )
        )
    if health["jobs"]["stale_running"] > 0:
        level = "red"
        stale = health["jobs"]["stale_running"]
        reasons.append(
            i18n_reason(
                f"{stale} tarefa(s) em curso sem heartbeat recente.",
                "health_reason_stale_jobs",
                count=stale,
            )
        )

    if level != "red":
        if disk is not None and disk >= DISK_WARN_PERCENT:
            level = "yellow"
            reasons.append(
                i18n_reason(f"Disco com {disk}% usado.", "health_reason_disk_warn", percent=disk)
            )
        if tle["exists"] and tle["age_hours"] is not None and tle["age_hours"] > TLE_STALE_HOURS:
            level = "yellow"
            reasons.append(
                i18n_reason(
                    f"TLE da ISS com {tle['age_hours']} h — actualizar.",
                    "health_reason_tle_stale",
                    hours=tle["age_hours"],
                )
            )
        if not health["backup"]["last_run"]:
            level = "yellow"
            reasons.append(
                i18n_reason(
                    "Nenhum backup efetuado nesta instalação.",
                    "health_reason_no_backup",
                )
            )

    if not reasons:
        reasons.append(i18n_reason("Todos os serviços saudáveis.", "health_reason_all_healthy"))
    result: dict[str, Any] = {
        "level": level,
        "label": _HEALTH_LABEL_PT.get(level, "—"),
        "label_key": _HEALTH_LABEL_KEYS.get(level),
        "reasons": reasons,
    }
    return result


def build_health_report() -> dict[str, Any]:
    """Constrói o relatório de saúde completo (chamar dentro de contexto de app)."""
    data_dir = get_ephemeris_data_dir()
    kernel_age = _file_age(data_dir / DE440_KERNEL_FILENAME)
    tle_age = _file_age(data_dir / "stations.txt")

    backup = get_backup_status()
    report: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "jobs": _jobs_snapshot(),
        "backup": {
            "running": bool(backup.get("running")),
            "last_result": backup.get("last_result"),
            "last_run": backup.get("last_run"),
        },
        "disk": _disk_usage(),
        "kernel": kernel_age,
        "tle": {
            **tle_age,
            "fresh": tle_age["exists"]
            and tle_age["age_hours"] is not None
            and tle_age["age_hours"] * 3600 < TLE_CACHE_TTL_SECONDS,
        },
        "database": _database_size(),
    }
    report["verdict"] = _verdict(report)
    return report
