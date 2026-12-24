# SPDX-License-Identifier: GPL-2.0-only
"""Criação automática de registos de observação a partir da galeria (R4-3).

Desde a R4-3 (24/12/2026) o diário de observações pode ser alimentado
automaticamente pelos metadados das imagens da Galeria (``target_name`` e
``captured_at``, extraídos dos FITS/EXIF na ingestão). A função
``ensure_observation_for_image`` é idempotente: liga a imagem a uma
observação existente quando o alvo e a data caem na mesma janela de
deduplicação (``AUTO_OBSERVATION_DEDUP_HOURS``) e cria um registo novo
apenas quando não existe qualquer candidato.

A automação é desactivável via ``AUTO_OBSERVATIONS=0`` e é accionada
depois de cada plate solving automático (ver ``app/astrometry/solver.py``)
ou manualmente via ``scripts/auto-observations.py``.
"""

import logging
from datetime import timedelta
from typing import Any

from flask import has_app_context

from app import db
from app.models import GalleryImage, Observation

logger = logging.getLogger(__name__)

# Valores possíveis do resultado de ``ensure_observation_for_image``.
ACTION_CREATED = "created"  # Novo registo de observação criado e ligado.
ACTION_LINKED = "linked"  # Imagem ligada a uma observação existente (dedup).
ACTION_SKIPPED = "skipped"  # Nada a fazer (já ligada, sem alvo ou sem data).

# Janela de deduplicação predefinida (horas) quando a configuração não existe.
DEFAULT_DEDUP_WINDOW_HOURS = 6


def _dedup_window_hours(app: Any) -> int:
    """Janela de deduplicação (horas) lida da configuração; mínimo 1 hora."""
    try:
        value = int(app.config.get("AUTO_OBSERVATION_DEDUP_HOURS", DEFAULT_DEDUP_WINDOW_HOURS))
    except (TypeError, ValueError):
        value = DEFAULT_DEDUP_WINDOW_HOURS
    return max(1, value)


def _find_duplicate_observation(
    user_id: int, target: str, observed_at: Any, window: timedelta
) -> Observation | None:
    """Procura a observação mais próxima do mesmo alvo dentro da janela.

    A comparação do alvo é insensível a maiúsculas/minúsculas (os metadados
    Seestar/FITS usam formas como ``M 31``, ``NGC 1499`` ou ``2PEncke``).
    O candidato mais próximo em tempo é escolhido em Python para não depender
    de funções SQL específicas de motor (``julianday`` etc.).
    """
    candidates = Observation.query.filter(
        Observation.user_id == user_id,
        Observation.observed_at.isnot(None),
        db.func.lower(Observation.target) == target.strip().lower(),
        Observation.observed_at >= observed_at - window,
        Observation.observed_at <= observed_at + window,
    ).all()
    if not candidates:
        return None
    return min(candidates, key=lambda obs: abs((obs.observed_at - observed_at).total_seconds()))


def _ensure_observation(
    flask_app: Any, image_id: int, commit: bool
) -> tuple[Observation | None, str]:
    """Implementação interna; exige um contexto de aplicação ativo."""
    image = GalleryImage.query.get(image_id)
    if image is None or image.observation_id is not None:
        return None, ACTION_SKIPPED

    target = (image.target_name or "").strip()
    observed_at = image.captured_at or image.created_at
    if not target or observed_at is None:
        return None, ACTION_SKIPPED

    window = timedelta(hours=_dedup_window_hours(flask_app))
    duplicate = _find_duplicate_observation(image.user_id, target, observed_at, window)
    if duplicate is not None:
        image.observation_id = duplicate.id
        if commit:
            db.session.commit()
        return duplicate, ACTION_LINKED

    observation = Observation(
        target=target,
        observed_at=observed_at,
        ra=image.ra if image.plate_solved else None,
        dec=image.dec if image.plate_solved else None,
        notes="Criada automaticamente a partir dos metadados das imagens da galeria.",
        user_id=image.user_id,
    )
    db.session.add(observation)
    db.session.flush()
    image.observation_id = observation.id
    if commit:
        db.session.commit()
    return observation, ACTION_CREATED


def ensure_observation_for_image(
    app: Any, image_id: int, commit: bool = True
) -> tuple[Observation | None, str]:
    """Garante um registo de observação para a imagem, com deduplicação.

    Devolve ``(observação, acção)``, em que a acção é
    ``ACTION_CREATED``, ``ACTION_LINKED`` ou ``ACTION_SKIPPED``.

    Regras:
      - A imagem tem de existir e ainda não pode ter ``observation_id``.
      - É necessário ``target_name`` (metadados FITS/EXIF) e uma data
        (``captured_at`` ou, em último recurso, ``created_at``).
      - Sem alvo ou sem data a imagem é ignorada (``ACTION_SKIPPED``): um
        registo de observação sem nome de alvo não é útil no diário.
      - Com ``commit=False`` as alterações são revertidas (modo simulação,
        usado pelo CLI ``scripts/auto-observations.py --dry-run``); a
        deduplicação continua a funcionar porque o autoflush do SQLAlchemy
        torna as observações recém-criadas visíveis na mesma transacção.

    Se já existir um contexto de aplicação ativo, é reutilizado (a sessão e
    os objetos devolvidos permanecem válidos para o chamador); caso
    contrário é criado um contexto próprio. Nunca propaga exceções:
    qualquer erro é registado no log e devolve ``(None, ACTION_SKIPPED)``,
    para não interferir no pipeline de solve.
    """
    flask_app = app._get_current_object() if hasattr(app, "_get_current_object") else app
    try:
        if has_app_context():
            return _ensure_observation(flask_app, image_id, commit)
        with flask_app.app_context():
            return _ensure_observation(flask_app, image_id, commit)
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass
        logger.exception("Falha ao criar observação automática para a imagem %s", image_id)
        return None, ACTION_SKIPPED


def ensure_observations_for_images(
    app: Any, image_ids: list[int], commit: bool = True
) -> dict[str, int]:
    """Processa várias imagens e devolve a contagem por acção.

    Usado pelo pipeline de solve automático e pelo CLI de retroactivação;
    uma falha numa imagem nunca interrompe as restantes.
    """
    counts = {ACTION_CREATED: 0, ACTION_LINKED: 0, ACTION_SKIPPED: 0}
    for image_id in image_ids:
        _, action = ensure_observation_for_image(app, image_id, commit=commit)
        counts[action] = counts.get(action, 0) + 1
    return counts
