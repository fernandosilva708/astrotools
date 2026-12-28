# SPDX-License-Identifier: GPL-2.0-only
"""Sugestões de alvos partilhadas entre o diário e as efemérides."""

from sqlalchemy import func

from app import db
from app.models import Observation


def user_target_suggestions(user_id: int, limit: int = 20) -> list[str]:
    """Alvos distintos das observações anteriores do utilizador (mais recentes).

    Alimenta o ``<datalist>`` do campo alvo nos formulários de registo/edição
    do diário e na página de efemérides: sugere os alvos já observados (útil
    para objectos favoritos e para corrigir a grafia). Consulta agregada única
    (``GROUP BY`` com a data mais recente de cada alvo), sem N+1, com o limite
    aplicado na própria BD.
    """
    rows = (
        db.session.query(Observation.target, func.max(Observation.observed_at).label("latest"))
        .filter(
            Observation.user_id == user_id,
            Observation.target.isnot(None),
            Observation.target != "",
        )
        .group_by(Observation.target)
        .order_by(func.max(Observation.observed_at).desc(), Observation.target.asc())
        .limit(limit)
        .all()
    )
    return [(target or "").strip() for (target, _latest) in rows if (target or "").strip()]
