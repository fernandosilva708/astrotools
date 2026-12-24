# SPDX-License-Identifier: GPL-2.0-only
"""Módulo de coordenação e execução de plate solving em segundo plano."""

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app import db
from app.astrometry.services import (
    AstapPlateSolver,
    PlateSolveResult,
    PlateSolveService,
)
from app.jobs import BackgroundJobService
from app.models import GalleryImage
from app.observations.auto import ACTION_SKIPPED, ensure_observation_for_image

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
            # R4-3: criação automática do registo de observação a partir dos
            # metadados da galeria (idempotente; desactivável com
            # AUTO_OBSERVATIONS=0). Ocorre mesmo quando o solve falha, pois o
            # diário aceita registos apenas com alvo e data.
            try:
                flask_app = (
                    app._get_current_object() if hasattr(app, "_get_current_object") else app
                )
                if flask_app.config.get("AUTO_OBSERVATIONS", True):
                    _, action = ensure_observation_for_image(app, image_id)
                    if action != ACTION_SKIPPED:
                        logger.info(
                            "Observação automática '%s' para a imagem %s.", action, image_id
                        )
            except Exception:
                logger.exception("Falha ao criar observação automática para a imagem %s", image_id)


def _max_solve_workers(app: Any) -> int:
    """Número máximo de solves concorrentes (configurável; mínimo 1)."""
    try:
        value = int(app.config.get("AUTO_SOLVE_MAX_WORKERS", 2))
    except (TypeError, ValueError):
        value = 2
    return max(1, value)


_solve_executor: ThreadPoolExecutor | None = None
_executor_lock = threading.Lock()


def _get_solve_executor(app: Any) -> ThreadPoolExecutor:
    """Devolve (criando se necessário) o pool global de solves automáticos.

    O pool é criado uma única vez por processo com o limite de concorrência
    da primeira configuração lida; alterações posteriores exigem restart do
    serviço (comportamento documentado em ``docs``/``AGENTS.md``).
    """
    global _solve_executor
    with _executor_lock:
        if _solve_executor is None:
            _solve_executor = ThreadPoolExecutor(
                max_workers=_max_solve_workers(app), thread_name_prefix="autosolve"
            )
        return _solve_executor


def schedule_auto_solve(app: Any, image_ids: list[int]) -> int:
    """Enfileira plate solving automático para imagens recém-importadas.

    Desde a R2-5 (24/12/2026) a execução usa um ``ThreadPoolExecutor`` com
    concorrência limitada (``AUTO_SOLVE_MAX_WORKERS``, predefinição 2):
    a abordagem anterior criava uma thread e um subprocesso ASTAP por
    imagem, o que bloqueou o Raspberry Pi numa importação de 1000 imagens.

    O lock atómico persistente em ``background_jobs`` continua a garantir
    que nunca se duplica uma resolução já em curso (seguro com WORKERS>1).
    Falhas são apenas registadas no log — a importação nunca é revertida
    por causa do solve automático.

    Devolve o número de resoluções enfileiradas.
    """
    if not image_ids:
        return 0
    flask_app = app._get_current_object() if hasattr(app, "_get_current_object") else app
    executor = _get_solve_executor(flask_app)
    queued = 0
    for image_id in image_ids:
        try:
            if _try_acquire_solve(flask_app, image_id):
                executor.submit(solve_pipeline_background, flask_app, image_id)
                queued += 1
        except Exception:
            logger.exception("Falha ao enfileirar solve automático para imagem %s", image_id)
    if queued:
        logger.info(
            "Solve automático enfileirado para %s imagem(ns) (concorrência máx. %s).",
            queued,
            _max_solve_workers(flask_app),
        )
    return queued


def _try_acquire_solve(app: Any, image_id: int) -> bool:
    """Adquire o lock atómico de solve para a imagem; ``False`` se já estiver em curso.

    Também valida a existência do ficheiro e marca ``astrometry_job_id``
    (sinal visível na UI de "em resolução"), tal como o fluxo manual.
    """
    with app.app_context():
        image = GalleryImage.query.get(image_id)
        if not image or not os.path.exists(image.filepath):
            return False
        job = BackgroundJobService.acquire(
            job_type="plate_solve",
            resource_key=_plate_solve_job_key(image_id),
            user_id=image.user_id,
            initial_result="A resolver (auto)...",
            stale_after_seconds=900,
        )
        if job is None:
            return False
        image.astrometry_job_id = "running_auto"
        db.session.commit()
        return True


def start_solving_thread(
    app: Any,
    image_id: int,
    mode: str = "auto",
    user_id: int | None = None,
) -> bool:
    """Inicia o plate solving de uma imagem pedida manualmente na UI.

    Mantém o comportamento histórico (thread dedicada por pedido), pois a
    acção é interactiva e pontual; a fila automática usa ``schedule_auto_solve``
    com pool de concorrência limitada (R2-5).
    """
    flask_app = app._get_current_object() if hasattr(app, "_get_current_object") else app
    with flask_app.app_context():
        image = GalleryImage.query.get(image_id)
        if not image or not os.path.exists(image.filepath):
            return False

        job = BackgroundJobService.acquire(
            job_type="plate_solve",
            resource_key=_plate_solve_job_key(image_id),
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
        # Capturado dentro do contexto: após o commit a instância fica
        # detached e o acesso a user_id fora do contexto rebentaria.
        image_user_id = image.user_id

    thread = threading.Thread(
        target=solve_pipeline_background,
        args=(flask_app, image_id, user_id or image_user_id, force_method),
    )
    thread.daemon = True
    thread.start()
    return True
