#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Pré-descarrega e valida o kernel JPL DE440 usado pelas efemérides.

O ficheiro é guardado em ``instance/ephem_data/de440.bsp``. A aplicação não
descarrega kernels durante a importação do módulo de efemérides; este script
permite preparar a instalação antes do primeiro arranque ou em modo offline.
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description="Pré-descarrega o kernel JPL DE440.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Descarrega novamente mesmo que o kernel local já exista.",
    )
    args = parser.parse_args()

    from app.ephemeris.service import (
        DE440_KERNEL_FILENAME,
        EphemerisDataUnavailable,
        get_ephemeris_data_dir,
        update_de440_kernel,
        validate_de440_kernel,
    )

    data_dir = get_ephemeris_data_dir()
    kernel_path = data_dir / DE440_KERNEL_FILENAME

    try:
        if kernel_path.is_file() and not args.force:
            validate_de440_kernel()
            print(f"Kernel DE440 já disponível e válido: {kernel_path}")
            return 0

        print(f"A descarregar e validar {DE440_KERNEL_FILENAME} em {data_dir}...")
        update_de440_kernel()
        validate_de440_kernel()
    except EphemerisDataUnavailable as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Erro ao descarregar o kernel DE440: {exc}", file=sys.stderr)
        return 1

    print(f"Kernel DE440 pronto: {kernel_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
