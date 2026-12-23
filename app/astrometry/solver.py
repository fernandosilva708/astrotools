# SPDX-License-Identifier: GPL-2.0-only
"""Módulo de coordenação e execução de plate solving em segundo plano."""

import logging
import os
import threading
from typing import Any

from app import db
from app.astrometry.services import (
    AstapPlateSolver,
    PlateSolveResult,
    PlateSolveService,
)
from app.jobs import BackgroundJobService
from app.models import GalleryImage

logger = logging.getLogger(__name__)


def _plate_solve_job_key(image_id: int) -> str:
    return f"plate_solve:{image_id}"


def extract_coords_from_wcs(wcs_filepath: str) -> tuple[float | None, float | None]:
    """Extrai as coordenadas RA e DEC de um ficheiro .wcs (mantido para retrocompatibilidade)."""
    if not os.path.exists(wcs_filepath):
        return None, None
    wcs_dict = AstapPlateSolver.parse_wcs_file(wcs_filepath)
    ra = wcs_dict.get("CRVAL1")
    dec = wcs_dict.get("CRVAL2")
    return (float(ra) if ra is not None else None, float(dec) if dec is not None else None)


def solve_image_sync(
    app: Any,
    image_id: int,
    user_id: int | None = None,
    force_method: str | None = None,
) -> PlateSolveResult:
    """Executa a resolução síncrona com fallback completo e registo de auditoria."""
    with app.app_context():
        image = GalleryImage.query.get(image_id)
        if not image:
            return PlateSolveResult(
                success=False,
                method="NONE",
                status="FALHOU",
                message="Registo da imagem não encontrado na base de dados.",
            )

        service = PlateSolveService(app)
        return service.solve_image(
            image_path=image.filepath,
            image_id=image.id,
            observation_id=image.observation_id,
            user_id=user_id or image.user_id,
            force_method=force_method,
        )


def solve_pipeline_background(
    app: Any,
    image_id: int,
    user_id: int | None = None,
    force_method: str | None = None,
) -> None:
    """Executa o pipeline completo (ASTAP -> fallback Astrometry.net) em thread em segundo plano."""
    job_key = _plate_solve_job_key(image_id)
    with app.app_context():
        image = GalleryImage.query.get(image_id)
        if not image:
            BackgroundJobService.finish(
                job_key,
                status="failed",
                last_result="Imagem não encontrada.",
                record_last_run=False,
            )
            return

        final_status = "completed"
        final_result = "Resolução concluída."
        try:
            service = PlateSolveService(app)
            result = service.solve_image(
                image_path=image.filepath,
                image_id=image.id,
                observation_id=image.observation_id,
                user_id=user_id or image.user_id,
                force_method=force_method,
            )
            final_status = "completed" if result.success else "failed"
            final_result = result.message
        except Exception as e:
            logger.exception(
                "Erro inesperado durante a execução do plate solve para imagem %s", image_id
            )
            final_status = "failed"
            final_result = f"Erro inesperado: {type(e).__name__}"
        finally:
            try:
                img_ref = GalleryImage.query.get(image_id)
                if img_ref and img_ref.astrometry_job_id:
                    img_ref.astrometry_job_id = None
                    db.session.commit()
            except Exception:
                db.session.rollback()
            BackgroundJobService.finish(
                job_key,
                status=final_status,
                last_result=final_result,
            )


def schedule_auto_solve(app: Any, image_ids: list[int]) -> int:
    """Enfileira plate solving automático para imagens recém-importadas.

    Reutiliza ``start_solving_thread`` (lock atómico persistente em
    ``background_jobs``), portanto é seguro com ``WORKERS>1`` e nunca duplica
    uma resolução já em curso. Falhas são apenas registadas no log — a
    importação nunca é revertida por causa do solve automático.

    Devolve o número de resoluções enfileiradas.
    """
    if not image_ids:
        return 0
    queued = 0
    for image_id in image_ids:
        try:
            if start_solving_thread(app, image_id, mode="auto"):
                queued += 1
        except Exception:
            logger.exception("Falha ao enfileirar solve automático para imagem %s", image_id)
    if queued:
        logger.info("Solve automático enfileirado para %s imagem(ns).", queued)
    return queued


def start_solving_thread(
    app: Any,
    image_id: int,
    mode: str = "auto",
    user_id: int | None = None,
) -> bool:
    """Inicia o processo de plate solving com lock atómico persistente na tabela BackgroundJob."""
    image = GalleryImage.query.get(image_id)
    if not image or not os.path.exists(image.filepath):
        return False

    job_key = _plate_solve_job_key(image_id)
    job = BackgroundJobService.acquire(
        job_type="plate_solve",
        resource_key=job_key,
        user_id=user_id or image.user_id,
        initial_result=f"A resolver ({mode})...",
        stale_after_seconds=900,
    )
    if job is None:
        return False

    force_method = None
    if mode == "offline":
        force_method = "ASTAP"
    elif mode == "online":
        force_method = "ASTROMETRY_NET"

    image.astrometry_job_id = f"running_{mode}"
    db.session.commit()

    flask_app = app._get_current_object() if hasattr(app, "_get_current_object") else app
    thread = threading.Thread(
        target=solve_pipeline_background,
        args=(flask_app, image_id, user_id or image.user_id, force_method),
    )
    thread.daemon = True
    thread.start()
    return True
