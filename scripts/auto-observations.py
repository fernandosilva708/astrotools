#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""CLI: retroactivar o diário de observações a partir da galeria (R4-3).

Percorre a galeria e cria automaticamente registos de observação para as
imagens ainda sem observação associada, usando os metadados FITS/EXIF
(``target_name`` e ``captured_at``). A deduplicação segue a mesma janela
configurável do pipeline automático (``AUTO_OBSERVATION_DEDUP_HOURS``,
predefinição 6 horas): imagens do mesmo alvo capturadas dentro da janela são
ligadas à mesma observação.

Indicado para:
  - popular o diário com o histórico já importado antes da R4-3;
  - reprocessar imagens cuja criação automática falhou;
  - simular o efeito com ``--dry-run`` antes de gravar.

Uso:
  ~/astrotools/venv/bin/python scripts/auto-observations.py [--dry-run]
"""

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app, db  # noqa: E402


def main() -> int:
    dry_run = "--dry-run" in sys.argv[1:]
    app = create_app(os.environ.get("APP_ENV", "production"))
    if not app.config.get("AUTO_OBSERVATIONS", True):
        print("auto_observations: desactivado (AUTO_OBSERVATIONS=0).")
        return 0

    with app.app_context():
        from app.models import GalleryImage
        from app.observations.auto import (
            ACTION_CREATED,
            ACTION_LINKED,
            ensure_observation_for_image,
        )

        pending_ids = [
            row[0]
            for row in db.session.query(GalleryImage.id)
            .filter(GalleryImage.observation_id.is_(None))
            .order_by(GalleryImage.id)
            .all()
        ]
        if not pending_ids:
            print("auto_observations: todas as imagens já têm observação associada.")
            return 0

        created = 0
        linked = 0
        skipped = 0
        for image_id in pending_ids:
            _, action = ensure_observation_for_image(app, image_id, commit=not dry_run)
            if action == ACTION_CREATED:
                created += 1
            elif action == ACTION_LINKED:
                linked += 1
            else:
                skipped += 1

        if dry_run:
            db.session.rollback()

        prefix = "[dry-run] " if dry_run else ""
        print(
            f"{prefix}auto_observations: {len(pending_ids)} imagens sem observação — "
            f"{created} observações novas, {linked} ligadas a observações existentes, "
            f"{skipped} ignoradas (sem alvo/data ou já ligadas)."
        )
        return 0


if __name__ == "__main__":
    sys.exit(main())
