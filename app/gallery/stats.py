# SPDX-License-Identifier: GPL-2.0-only
"""Agregação de estatísticas da galeria (página /gallery/stats).

Os totais são calculados com consultas agregadas (SQLite), mantendo o custo
baixo num Raspberry Pi mesmo com galerias grandes. A série mensal usa
``captured_at`` quando existe e recorre a ``created_at`` como recurso (a data
de importação), convertida para o fuso local do utilizador antes de agrupar
por ano/mês.
"""

from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func

from app import db
from app.models import GalleryImage
from app.timezone_utils import to_local_time

# Janela do gráfico mensal: últimos 12 meses (incluindo o mês corrente).
MONTHLY_MONTHS = 12
# Número de alvos no gráfico "alvos mais capturados".
TOP_TARGETS_LIMIT = 10


def collect_gallery_stats(user_id: int, tz: ZoneInfo) -> dict:
    """Calcula as estatísticas da galeria de um utilizador.

    Devolve um dicionário com os totais (imagens, resolvidas por plate
    solving, com backup, tempo de exposição total), a série mensal dos
    últimos 12 meses (chaves ``AAAA-MM`` no fuso local, do mais antigo para
    o mais recente) e o topo de alvos por número de imagens (empates
    alfabéticos para ordem estável).
    """
    total_images = GalleryImage.query.filter_by(user_id=user_id).count()
    plate_solved = GalleryImage.query.filter_by(user_id=user_id, plate_solved=True).count()
    backed_up = GalleryImage.query.filter_by(user_id=user_id, backup_status=True).count()

    total_exposure = (
        db.session.query(func.coalesce(func.sum(GalleryImage.exposure_time), 0.0))
        .filter(GalleryImage.user_id == user_id)
        .scalar()
    )
    total_exposure = float(total_exposure or 0.0)

    solved_pct = round(plate_solved / total_images * 100, 1) if total_images else 0.0

    # Topo de alvos por número de imagens (ignora registos sem alvo nomeado).
    top_rows = (
        db.session.query(GalleryImage.target_name, func.count(GalleryImage.id))
        .filter(
            GalleryImage.user_id == user_id,
            GalleryImage.target_name.isnot(None),
            GalleryImage.target_name != "",
        )
        .group_by(GalleryImage.target_name)
        .order_by(func.count(GalleryImage.id).desc(), GalleryImage.target_name.asc())
        .limit(TOP_TARGETS_LIMIT)
        .all()
    )
    top_targets = [{"target": target, "count": int(count)} for target, count in top_rows]

    # Agrupamento mensal no fuso local do utilizador: carrega apenas a data
    # efetiva (captura com recurso à importação) — uma galeria com milhares de
    # imagens não pode ser toda em memória.
    monthly_counts: Counter[tuple[int, int]] = Counter()
    effective_rows = (
        db.session.query(
            func.coalesce(GalleryImage.captured_at, GalleryImage.created_at).label("effective")
        )
        .filter(GalleryImage.user_id == user_id)
        .all()
    )
    for (effective_at,) in effective_rows:
        local_dt = to_local_time(effective_at, tz)
        if local_dt is not None:
            monthly_counts[(local_dt.year, local_dt.month)] += 1

    # Série dos últimos 12 meses terminando no mês local corrente.
    now_local = datetime.now(tz)
    monthly = []
    year, month = now_local.year, now_local.month
    for _ in range(MONTHLY_MONTHS):
        monthly.append(
            {
                "key": f"{year:04d}-{month:02d}",
                "count": int(monthly_counts.get((year, month), 0)),
            }
        )
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    monthly.reverse()

    return {
        "total_images": int(total_images),
        "plate_solved": int(plate_solved),
        "solved_pct": solved_pct,
        "backed_up": int(backed_up),
        "total_exposure_seconds": total_exposure,
        "monthly": monthly,
        "top_targets": top_targets,
    }
