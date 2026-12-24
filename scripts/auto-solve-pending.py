#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""CLI: enfileira plate solving para imagens pendentes (R2-5).

Percorre a galeria e enfileira resolução automática (ASTAP com fallback
Astrometry.net) para todas as imagens ainda não resolvidas. Usa o mesmo
pool de concorrência limitada do solve automático pós-ingestão
(``AUTO_SOLVE_MAX_WORKERS``, predefinição 2), portanto é seguro correr em
segundo plano no Raspberry Pi e repetidamente — o lock atómico em
``background_jobs`` evita duplicar resoluções já em curso ou concluídas.

Indicado para:
  - recuperação após reinício (locks/tentativas órfãs);
  - importações grandes do Seestar cujos solves automáticos foram
    interrompidos;
  - verificação periódica de ficheiros por resolver (TODO.md).

Uso:
  ~/astrotools/venv/bin/python scripts/auto-solve-pending.py
"""

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app, db  # noqa: E402


def main() -> int:
    app = create_app(os.environ.get("APP_ENV", "production"))
    with app.app_context():
        from app.astrometry.solver import schedule_auto_solve
        from app.models import GalleryImage

        pending_ids = [
            row[0]
            for row in db.session.query(GalleryImage.id)
            .filter(GalleryImage.plate_solved.is_(False))
            .order_by(GalleryImage.id)
            .all()
        ]
        if not pending_ids:
            print("auto_solve_pending: nenhuma imagem pendente de resolução.")
            return 0

        queued = schedule_auto_solve(app, pending_ids)
        print(
            f"auto_solve_pending: {len(pending_ids)} imagens pendentes, "
            f"{queued} enfileiradas (o resto já tem solve em curso)."
        )
        return 0


if __name__ == "__main__":
    sys.exit(main())
