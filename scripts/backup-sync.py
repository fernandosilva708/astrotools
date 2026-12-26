#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""CLI da Fase B/C do pipeline de cópia (Seestar -> Raspberry Pi -> Cloud).

CLI manual de diagnóstico/recuperação: os backups são acionados pelos botões
da página ``/backup``. Partilha o MESMO lock atómico (``background_jobs``)
que a UI — duas execuções concorrentes são impossíveis por desenho.

Modos:
  sync          (predefinição) Fase B: ``rclone copy`` verificado via lsjson.
  purge         Fase C: elimina localmente apenas ficheiros verificados no
                remoto (``upload_status == 'uploaded'``).
  retry-failed  alias de ``sync`` para re-tentar cópias falhadas (o ``rclone
                copy`` é idempotente e a verificação lsjson cobre tudo).
  database      cópia da base de dados: snapshot coerente (API ``backup`` do
                ``sqlite3``) enviado para a pasta ``backups`` do destino
                remoto e verificado via lsjson (``app.backup.database``).
  prune         poda manual dos snapshots antigos da base de dados no remoto
                (aplica ``DB_BACKUP_KEEP`` sem criar um snapshot novo).
  status        imprime o resumo do pipeline em JSON e sai sem efeitos.

Nunca corre ``rclone sync`` nem ``--fast-list``; ver ``app.backup.sync``.
"""

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Pipeline de cópia AstroTools (Fase B/C).")
    parser.add_argument(
        "mode",
        nargs="?",
        default="sync",
        choices=["sync", "purge", "retry-failed", "database", "prune", "status"],
        help="Modo de execução (predefinição: sync).",
    )
    args = parser.parse_args()

    app = create_app(os.environ.get("APP_ENV", "production"))
    with app.app_context():
        from app.backup.sync import pipeline_status, purge_local_uploaded, run_phase_b

        if args.mode == "status":
            print(json.dumps(pipeline_status(), ensure_ascii=False, indent=2))
            return 0

        if args.mode == "purge":
            removed = purge_local_uploaded()
            print(f"retention: {removed} ficheiros locais eliminados (verificados no remoto).")
            return 0

        if args.mode == "database":
            from app.backup.database import run_database_backup

            result = run_database_backup(triggered_by="cli")
            print(f"database: [{result['status']}] {result['result']}")
            return 0 if result["ok"] else 1

        if args.mode == "prune":
            from app import get_runtime_config
            from app.backup.database import prune_old_snapshots

            remote = (get_runtime_config("RCLONE_REMOTE", "") or "").strip()
            if not remote:
                print("prune: RCLONE_REMOTE não está definido nas configurações.")
                return 1
            kept, removed = prune_old_snapshots(remote)
            print(f"prune: {removed} snapshot(s) antigo(s) removido(s) ({kept} mantido(s)).")
            return 0

        # sync / retry-failed
        result = run_phase_b(triggered_by="cli")
        print(f"{args.mode}: [{result['status']}] {result['result']}")
        return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
