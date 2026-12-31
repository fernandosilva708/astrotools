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
  restore-db    restaura a base local a partir de um snapshot remoto verificado
                (--snapshot NOME ou o mais recente; exige --yes).

Nunca corre ``rclone sync`` nem ``--fast-list``; ver ``app.backup.sync``.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import correlation_id, create_app  # noqa: E402


def _restore_database(snapshot_name: str | None, assume_yes: bool) -> int:
    """Restaura a base SQLite a partir de um snapshot remoto com segurança."""
    from app.backup.database import (
        database_file_path,
        download_snapshot,
        list_remote_snapshots,
        verify_sqlite_integrity,
    )

    if not assume_yes:
        print("restore-db: é obrigatório confirmar com --yes (operação destrutiva).")
        return 1

    try:
        db_path = database_file_path()
    except ValueError as exc:
        print(f"restore-db: {exc}")
        return 1

    from app import get_runtime_config

    try:
        remote = (
            get_runtime_config("RCLONE_REMOTE", "") or os.environ.get("RCLONE_REMOTE") or ""
        ).strip()
        snapshots = list_remote_snapshots(remote)
    except Exception as exc:
        print(f"restore-db: não foi possível listar snapshots: {exc}")
        return 1

    if not snapshots:
        print("restore-db: não existem snapshots remotos.")
        return 1
    chosen = snapshot_name or snapshots[0]["name"]
    if chosen not in {s["name"] for s in snapshots}:
        print(f"restore-db: snapshot {chosen!r} não encontrado no remoto.")
        return 1

    service = "astrotools.service"
    service_stopped = False

    def _systemctl(action: str) -> bool:
        try:
            res = subprocess.run(
                ["sudo", "-n", "systemctl", action, service],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    print(f"restore-db: a parar {service}...")
    service_stopped = _systemctl("stop")
    if not service_stopped:
        print("AVISO: não foi possível parar o serviço; garanta que a app não está a escrever.")

    safety_copy: Path | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="astrotools-restore-") as tmp:
            downloaded = download_snapshot(chosen, Path(tmp))
            if db_path.is_file():
                safety_copy = db_path.with_name(
                    f"{db_path.name}.pre-restore-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
                )
                shutil.copy2(db_path, safety_copy)
            os.replace(downloaded, db_path)
            # Em WAL, ficheiros -wal/-shm órfãos da instância anterior podem
            # ser replayados sobre a base restaurada e mascarar os dados novos.
            for suffix in ("-wal", "-shm"):
                Path(f"{db_path}{suffix}").unlink(missing_ok=True)
        if not verify_sqlite_integrity(db_path):
            raise RuntimeError("A base restaurada falhou a verificação de integridade.")
        print(f"restore-db: {chosen} restaurado em {db_path} (cópia de segurança: {safety_copy}).")
        return 0
    except Exception as exc:
        print(f"restore-db: FALHA: {exc}")
        if safety_copy and safety_copy.is_file() and not db_path.is_file():
            shutil.copy2(safety_copy, db_path)
            print("restore-db: base anterior recuperada da cópia de segurança.")
        return 1
    finally:
        if service_stopped:
            print(f"restore-db: a reiniciar {service}...")
            _systemctl("start")


def main() -> int:
    parser = argparse.ArgumentParser(description="Pipeline de cópia AstroTools (Fase B/C).")
    parser.add_argument(
        "mode",
        nargs="?",
        default="sync",
        choices=["sync", "purge", "retry-failed", "database", "prune", "status", "restore-db"],
        help="Modo de execução (predefinição: sync).",
    )
    parser.add_argument(
        "--snapshot", help="Nome do snapshot para restore-db (predefinição: mais recente)."
    )
    parser.add_argument(
        "--yes", action="store_true", help="Confirma operações destrutivas (restore-db)."
    )
    args = parser.parse_args()

    app = create_app(os.environ.get("APP_ENV", "production"))
    correlation_id.set("cli:backup-sync")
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

        if args.mode == "restore-db":
            return _restore_database(args.snapshot, args.yes)

        # sync / retry-failed
        result = run_phase_b(triggered_by="cli")
        print(f"{args.mode}: [{result['status']}] {result['result']}")
        return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
