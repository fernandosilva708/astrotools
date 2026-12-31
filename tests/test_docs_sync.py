# SPDX-License-Identifier: GPL-2.0-only
"""Guardas de sincronização da documentação e do workflow de CI."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_ci_example_sincronizado_com_workflow_real():
    """``docs/ci.yml.example`` não pode divergir do workflow ativo."""
    real = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    example = (ROOT / "docs" / "ci.yml.example").read_text(encoding="utf-8")
    assert real == example


def test_agents_e_gemini_mantem_se_iguais():
    """AGENTS.md e GEMINI.md partilham o mesmo contexto; evitar deriva."""
    assert (ROOT / "AGENTS.md").read_text(encoding="utf-8") == (ROOT / "GEMINI.md").read_text(
        encoding="utf-8"
    )


def test_numeracao_das_seccoes_do_guia_de_backup_sequencial():
    """As secções do guia de backup estão numeradas de forma sequencial (1..N)."""
    content = (ROOT / "docs" / "BACKUP_GUIDE.md").read_text(encoding="utf-8")
    numbers = [int(m.group(1)) for m in re.finditer(r"^## (\d+)\.", content, re.MULTILINE)]
    assert numbers == list(range(1, len(numbers) + 1))


def test_readme_documenta_restore_db():
    """O README menciona o CLI de restauro automatizado da base de dados."""
    content = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "backup-sync.py restore-db" in content


def test_workflow_ci_impõe_cobertura_minima_e_deploy_exclui_artefactos(tmp_path):
    """O CI exige cobertura ≥ 95% e o deploy não copia artefactos de desenvolvimento."""
    content = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "--cov-fail-under=95" in content
    for excluded in (".playwright-mcp", ".pytest_cache", ".ruff_cache", ".serena"):
        assert f"--exclude '{excluded}'" in content
