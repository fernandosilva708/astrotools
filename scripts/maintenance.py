#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""CLI de manutenção/housekeeping da base de dados AstroTools.

Mantém o SQLite contido no cartão SD da Raspberry Pi: remove cache expirada,
eventos antigos do rate limiter, sessões de backup antigas e jobs terminados
(preservando os singletons de estado), e consolida o WAL.

Modos:
  prune       (predefinição) executa as purgas selecionadas. Sem flags de
              categoria, executa todas (``--all`` implícito).
  checkpoint  executa apenas ``PRAGMA wal_checkpoint(TRUNCATE)``.
  vacuum      executa ``VACUUM`` (reclama espaço; operação mais pesada).

Exemplos:
  python scripts/maintenance.py prune --dry-run
  python scripts/maintenance.py prune --all
  python scripts/maintenance.py prune --cache --rate-limits
  python scripts/maintenance.py prune --session-days 365 --job-days 180
  python scripts/maintenance.py checkpoint

O timer systemd ``astrotools-maintenance.timer`` corre ``prune --all``
semanalmente.
"""

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos (separado para facilitar testes)."""
    parser = argparse.ArgumentParser(
        description="Manutenção da base de dados AstroTools (housekeeping para Raspberry Pi)."
    )
    parser.add_argument(
        "action",
        nargs="?",
        default="prune",
        choices=["prune", "checkpoint", "vacuum"],
        help="Ação de manutenção (predefinição: prune).",
    )
    parser.add_argument("--all", action="store_true", help="Purgar todas as categorias.")
    parser.add_argument("--cache", action="store_true", help="Purgar cache externa expirada.")
    parser.add_argument(
        "--rate-limits", action="store_true", help="Purgar eventos antigos do rate limiter."
    )
    parser.add_argument(
        "--sessions", action="store_true", help="Purgar sessões de backup terminadas antigas."
    )
    parser.add_argument(
        "--jobs", action="store_true", help="Purgar jobs terminados antigos (por recurso)."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Apenas contar o que seria removido, sem escrever na BD.",
    )
    parser.add_argument(
        "--no-checkpoint",
        action="store_true",
        help="Não executar wal_checkpoint no fim da purga.",
    )
    parser.add_argument("--rate-days", type=int, default=7, help="Retenção de eventos (dias).")
    parser.add_argument(
        "--session-days", type=int, default=180, help="Retenção de sessões de backup (dias)."
    )
    parser.add_argument(
        "--job-days", type=int, default=90, help="Retenção de jobs terminados (dias)."
    )
    parser.add_argument(
        "--batch-size", type=int, default=500, help="Tamanho dos lotes de eliminação."
    )
    parser.add_argument("--json", action="store_true", help="Imprimir relatório em JSON.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada do CLI; devolve o código de saída do processo."""
    args = build_parser().parse_args(argv)

    app = create_app(os.environ.get("APP_ENV", "production"))
    with app.app_context():
        from app.maintenance import checkpoint_wal, run_maintenance, vacuum_database

        if args.action == "checkpoint":
            result = checkpoint_wal()
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    "checkpoint: WAL consolidado."
                    if result.get("ok")
                    else f"checkpoint: falhou ({result.get('error')})."
                )
            return 0 if result.get("ok") else 1

        if args.action == "vacuum":
            ok = vacuum_database()
            print("vacuum: espaço reclamado com sucesso." if ok else "vacuum: falhou (ver logs).")
            return 0 if ok else 1

        any_category = any([args.cache, args.rate_limits, args.sessions, args.jobs])
        all_categories = args.all or not any_category
        report = run_maintenance(
            cache=all_categories or args.cache,
            rate_limits=all_categories or args.rate_limits,
            sessions=all_categories or args.sessions,
            jobs=all_categories or args.jobs,
            rate_days=args.rate_days,
            session_days=args.session_days,
            job_days=args.job_days,
            batch_limit=args.batch_size,
            dry_run=args.dry_run,
            checkpoint=not args.no_checkpoint,
        )

        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        prefix = "[dry-run] " if report["dry_run"] else ""
        print(f"{prefix}Manutenção da base de dados")
        labels = {
            "external_cache": "cache expirada",
            "rate_limit_events": "eventos de rate limit",
            "backup_sessions": "sessões de backup antigas",
            "background_jobs": "jobs terminados antigos",
        }
        for key, label in labels.items():
            print(f"  - {label}: {report['deleted'].get(key, 0)}")
        wal = report.get("checkpoint")
        if wal is not None:
            print("  - wal_checkpoint: " + ("ok" if wal.get("ok") else f"falha {wal.get('error')}"))
        return 0


if __name__ == "__main__":
    sys.exit(main())
