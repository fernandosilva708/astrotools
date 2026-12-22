#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Preenche escala, orientação e campo de tentativas de plate-solve antigas.

As tentativas registadas antes da correção da extração WCS têm estes campos a
``NULL``, apesar de o ficheiro ``.wcs`` associado existir. Este script percorre
as tentativas com sucesso, reinterpreta o ``.wcs`` correspondente (combinando
com as dimensões reais da imagem) e atualiza a base de dados.

Uso::

    python scripts/backfill_wcs_diagnostics.py [--dry-run]
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Recalcula escala/orientação/campo de plate-solves já concluídos."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simula o preenchimento sem gravar alterações na base de dados.",
    )
    args = parser.parse_args()

    from app import create_app, db
    from app.astrometry.services import AstapPlateSolver
    from app.models import PlateSolveAttempt

    app = create_app()
    with app.app_context():
        attempts = (
            PlateSolveAttempt.query.filter(
                PlateSolveAttempt.status == "SUCESSO",
                PlateSolveAttempt.scale_arcsec_per_pixel.is_(None),
                PlateSolveAttempt.wcs_file.isnot(None),
            )
            .order_by(PlateSolveAttempt.id)
            .all()
        )

        updated = 0
        skipped = 0
        for attempt in attempts:
            wcs_path = attempt.wcs_file
            if not wcs_path or not Path(wcs_path).is_file():
                skipped += 1
                continue

            try:
                wcs_data = AstapPlateSolver.parse_wcs_file(wcs_path)
                img_width, img_height = AstapPlateSolver.get_image_dimensions(attempt.image_path)
                sol = AstapPlateSolver.extract_solution_from_wcs(
                    wcs_data, image_width=img_width, image_height=img_height
                )
            except Exception:
                skipped += 1
                continue

            attempt.scale_arcsec_per_pixel = sol.get("scale_arcsec_per_pixel")
            attempt.orientation_deg = sol.get("orientation_deg")
            attempt.fov_width_deg = sol.get("fov_width_deg")
            attempt.fov_height_deg = sol.get("fov_height_deg")
            updated += 1

            if updated % 100 == 0:
                if not args.dry_run:
                    db.session.commit()
                print(f"  ... {updated} processadas")

        if not args.dry_run:
            db.session.commit()

        verb = "Atualizáveis" if args.dry_run else "Atualizadas"
        print(f"{verb}: {updated} | Sem .wcs válido: {skipped} | Total candidato: {len(attempts)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
