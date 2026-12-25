# SPDX-License-Identifier: GPL-2.0-only
"""Guarda de regressão: os scripts CLI em ``scripts/`` têm de compilar.

A suite do CI cobre apenas o pacote ``app/`` (``--cov=app``); os scripts são
pontos de entrada operacionais (backup, auto-solve, auto-observações,
healthcheck, init-db) e não são importados por nenhum teste. Um erro de
sintaxe num deles só surgiria em runtime na Raspberry Pi. Esta guarda
compila todos os scripts em memória (``compile``) e garante que cada um
declara a licença SPDX do projeto (convenção dos ficheiros Python).
"""

from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"


def _script_files():
    return sorted(SCRIPTS_DIR.glob("*.py"))


def test_all_scripts_compile():
    """Todos os ``scripts/*.py`` passam a compilação de sintaxe."""
    failures = []
    for path in _script_files():
        source = path.read_text(encoding="utf-8")
        try:
            compile(source, str(path), "exec")
        except SyntaxError as exc:
            failures.append(f"{path.name}:{exc.lineno}: {exc.msg}")
    assert not failures, "Scripts com erro de sintaxe:\n" + "\n".join(failures)


def test_all_scripts_declare_license():
    """Cada script declara a licença SPDX nas primeiras duas linhas."""
    offenders = []
    for path in _script_files():
        header = "".join(path.read_text(encoding="utf-8").splitlines(keepends=True)[:2])
        if "SPDX-License-Identifier" not in header:
            offenders.append(path.name)
    assert not offenders, f"Scripts sem licença SPDX: {offenders}"
