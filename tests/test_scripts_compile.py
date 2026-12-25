# SPDX-License-Identifier: GPL-2.0-only
"""Guarda de regressão: os scripts operacionais têm de ser válidos.

A suite do CI cobre apenas o pacote ``app/`` (``--cov=app``); os scripts são
pontos de entrada operacionais (backup, auto-solve, auto-observações,
healthcheck, init-db, setup) e não são importados por nenhum teste. Um erro
de sintaxe num deles só surgiria em runtime na Raspberry Pi. Esta guarda:

- compila todos os ``scripts/*.py`` em memória (``compile``) e garante que
  cada um declara a licença SPDX do projeto (convenção dos ficheiros Python);
- verifica a sintaxe de todos os ``*.sh`` do repositório com ``bash -n``
  (skip defensivo se o bash não estiver disponível, ex.: runner Windows sem
  Git Bash no PATH) e garante a licença SPDX nas primeiras linhas.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"


def _script_files():
    return sorted(SCRIPTS_DIR.glob("*.py"))


def _shell_files():
    """Todos os ``*.sh`` do repositório (raiz e ``scripts/``)."""
    return sorted(ROOT.glob("*.sh")) + sorted(SCRIPTS_DIR.glob("*.sh"))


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
    """Cada script Python declara a licença SPDX nas primeiras duas linhas."""
    offenders = []
    for path in _script_files():
        header = "".join(path.read_text(encoding="utf-8").splitlines(keepends=True)[:2])
        if "SPDX-License-Identifier" not in header:
            offenders.append(path.name)
    assert not offenders, f"Scripts sem licença SPDX: {offenders}"


def test_shell_scripts_syntax():
    """Todos os ``*.sh`` passam ``bash -n`` (verificação de sintaxe)."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash não disponível neste ambiente")
    failures = []
    for path in _shell_files():
        proc = subprocess.run(
            [bash, "-n", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            failures.append(f"{path.name}: {proc.stderr.strip()}")
    assert not failures, "Scripts shell com erro de sintaxe:\n" + "\n".join(failures)


def test_shell_scripts_declare_license():
    """Cada script shell declara a licença SPDX nas primeiras duas linhas."""
    offenders = []
    for path in _shell_files():
        header = "".join(path.read_text(encoding="utf-8").splitlines(keepends=True)[:2])
        if "SPDX-License-Identifier" not in header:
            offenders.append(path.name)
    assert not offenders, f"Scripts shell sem licença SPDX: {offenders}"
