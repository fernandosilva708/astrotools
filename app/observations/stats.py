# SPDX-License-Identifier: GPL-2.0-only
"""Agregação de estatísticas do diário de observações (página /observations/stats).

Os totais são calculados com consultas agregadas (SQLite), o que mantém o
custo baixo num Raspberry Pi mesmo com diários longos: apenas a coluna
``observed_at`` é carregada para a agrupación mensal em Python, convertida
para o fuso local do utilizador antes de agrupar por ano/mês.
"""

from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func

from app import db
from app.models import GalleryImage, Observation
from app.timezone_utils import to_local_time

# Janela do gráfico mensal: últimos 12 meses (incluindo o mês corrente).
MONTHLY_MONTHS = 12
# Número de alvos no gráfico "alvos mais observados".
TOP_TARGETS_LIMIT = 10


def format_exposure(total_seconds: float | None) -> str:
    """Formata o tempo de exposição total (segundos) de forma neutra em idioma.

    Devolve um traço quando não há registo de exposição; acima de uma hora
    omite os segundos para manter os cartões legíveis em ecrãs pequenos.
    """
    if not total_seconds or total_seconds <= 0:
        return "—"
    total = int(round(total_seconds))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def collect_observation_stats(user_id: int, tz: ZoneInfo) -> dict:
    """Calcula as estatísticas de observação de um utilizador.

    Devolve um dicionário com os totais (observações, imagens, exposição,
    alvos distintos), a série mensal dos últimos 12 meses (chaves ``AAAA-MM``
    no fuso local, do mais antigo para o mais recente) e o topo de alvos
    ordenado por contagem (empates alfabéticos para ordem estável).
    """
    total_observations = Observation.query.filter_by(user_id=user_id).count()
    total_images = GalleryImage.query.filter_by(user_id=user_id).count()

    total_exposure = (
        db.session.query(func.coalesce(func.sum(GalleryImage.exposure_time), 0.0))
        .filter(GalleryImage.user_id == user_id)
        .scalar()
    )
    total_exposure = float(total_exposure or 0.0)

    distinct_targets = (
        db.session.query(func.count(func.distinct(Observation.target)))
        .filter(Observation.user_id == user_id)
        .scalar()
    )
    distinct_targets = int(distinct_targets or 0)

    # Topo de alvos por número de observações (empates alfabéticos).
    top_rows = (
        db.session.query(Observation.target, func.count(Observation.id))
        .filter(Observation.user_id == user_id)
        .group_by(Observation.target)
        .order_by(func.count(Observation.id).desc(), Observation.target.asc())
        .limit(TOP_TARGETS_LIMIT)
        .all()
    )
    top_targets = [{"target": target, "count": int(count)} for target, count in top_rows]

    # Agrupación mensal no fuso local do utilizador: só a coluna de datas é
    # carregada (um diário com milhares de entradas não pode ser todo em
    # memória). Observações sem data são ignoradas no gráfico, mas contam
    # nos totais.
    monthly_counts: Counter[tuple[int, int]] = Counter()
    observed_rows = (
        db.session.query(Observation.observed_at)
        .filter(Observation.user_id == user_id, Observation.observed_at.isnot(None))
        .all()
    )
    for (observed_at,) in observed_rows:
        local_dt = to_local_time(observed_at, tz)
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
        "total_observations": int(total_observations),
        "total_images": int(total_images),
        "total_exposure_seconds": total_exposure,
        "distinct_targets": distinct_targets,
        "monthly": monthly,
        "top_targets": top_targets,
    }
