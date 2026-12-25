# SPDX-License-Identifier: GPL-2.0-only
"""Guarda: os testes não podem usar ``importlib.reload`` em módulos da app.

``importlib.reload`` re-executa o módulo no lugar e substitui as suas classes
e constantes por objetos novos. Os módulos que fizeram ``from app.x import Y``
no import (``app.ephemeris.routes``, ``app.tonight.service``,
``app.planner.routes``, ``app.dashboard/routes``) mantêm as referências
antigas, e os ``except ClasseAntiga`` deixam de apanhar as exceções
``ClasseNova`` criadas pelos testes — falhas dependentes da ordem de execução
(observado em 25/12/2026: 503 → 500 em ``test_ephemeris.py`` quando
``test_etapa2.py`` recarregava ``app.ephemeris.service``).

Para testar código de importação sem efeitos secundários, carregar o módulo
numa entrada isolada de ``sys.modules`` com
``importlib.util.spec_from_file_location`` (ver
``test_ephemeris_service_import_has_no_io_side_effects``).
"""

import re
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

RELOAD_CALL = re.compile(r"importlib\.reload\s*\(")


def test_no_importlib_reload_in_tests():
    """Nenhum ficheiro de teste usa ``importlib.reload``."""
    offenders = []
    for path in sorted(TESTS_DIR.glob("test_*.py")):
        text = path.read_text(encoding="utf-8")
        for match in RELOAD_CALL.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            offenders.append(f"{path.name}:{line}")
    assert not offenders, f"importlib.reload proibido nos testes: {offenders}"
