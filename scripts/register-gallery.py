#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""CLI: registar ficheiros de imagem já presentes na pasta da galeria.

Cenário típico: fotografias copiadas manualmente para a pasta de uploads
(disco externo, outra instalação, recuperação de backup) existem no disco mas
não estão indexadas na base de dados — não aparecem na galeria nem entram no
pipeline de backup. Este CLI percorre a pasta, cria um ``GalleryImage`` por
ficheiro novo (com deduplicação sha256 e extração de metadados FITS/EXIF) e
devolve um resumo.

Indicado para:
  - migração de coleções existentes para o AstroTools;
  - recuperação após reinstalação (ficheiros preservados, BD recriada);
  - verificação de ficheiros "órfãos" no disco.

Opções:
  --folder RUTA   Pasta a percorrer (predefinição: pasta de uploads da galeria).
  --dry-run       Conta os candidatos sem escrever na base de dados.
  --solve         Enfileira plate solving automático para as imagens registadas.

Uso:
  ~/astrotools/venv/bin/python scripts/register-gallery.py [--dry-run] [--solve]
"""

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument(
        "--folder", default=None, help="Pasta da galeria (predefinição: configurada)"
    )
    parser.add_argument("--dry-run", action="store_true", help="Apenas contar, sem escrever na BD")
    parser.add_argument("--solve", action="store_true", help="Enfileira plate solving automático")
    args = parser.parse_args()

    app = create_app(os.environ.get("APP_ENV", "production"))
    with app.app_context():
        from app.gallery.register import register_existing_images

        try:
            summary = register_existing_images(folder=args.folder, dry_run=args.dry_run)
        except (FileNotFoundError, ValueError) as exc:
            print(f"register-gallery: {exc}", file=sys.stderr)
            return 1

        verbo = "registariam" if args.dry_run else "registadas"
        print(
            f"register-gallery: {summary['registered']} imagens {verbo} "
            f"({summary['scanned']} ficheiros de imagem analisados; "
            f"{summary['skipped_exists']} já registados, "
            f"{summary['skipped_duplicate']} duplicados por conteúdo)."
        )

        if args.solve and summary["ids"] and not args.dry_run:
            from app.astrometry.solver import schedule_auto_solve

            enfileiradas = schedule_auto_solve(app, summary["ids"])
            print(f"register-gallery: {enfileiradas} imagens enfileiradas para plate solving.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
