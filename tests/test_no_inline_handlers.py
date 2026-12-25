# SPDX-License-Identifier: GPL-2.0-only
"""Testes de guarda do requisito R2-2/R2-4: zero JavaScript/CSS inline nos templates.

Garante que não voltam a entrar handlers inline (onclick/onsubmit/onchange/
oninput), blocos ``<script>`` sem ``src`` (excepto CDNs), blocos ``<style>``
nem atributos ``style="..."`` em ``app/templates/``. Novos comportamentos devem
usar ficheiros dedicados em ``app/static/js`` e ``app/static/css``.
"""

import re
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "app" / "templates"

# Handlers inline proibidos em atributos HTML.
INLINE_HANDLERS = re.compile(
    r"\bon(click|submit|change|input|load|error|focus|blur)\s*=", re.IGNORECASE
)

# Blocos <script> sem atributo src (CDNs também usam src, portanto só apanhamos
# blocos <script>...</script> com conteúdo interno).
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc\s*=)[^>]*>", re.IGNORECASE)

INLINE_STYLE = re.compile(r"<style[\s>]", re.IGNORECASE)

# Atributos style="..." / style='...' (R2-4: migrados para classes CSS dedicadas
# em app/static/css/, permitindo remover 'unsafe-inline' de style-src na CSP).
INLINE_STYLE_ATTR = re.compile(r"""\bstyle\s*=\s*["']""", re.IGNORECASE)


def _template_files():
    return sorted(TEMPLATES_DIR.rglob("*.html"))


def test_no_templates_with_inline_handlers():
    offenders = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        if INLINE_HANDLERS.search(text):
            offenders.append(str(path.relative_to(TEMPLATES_DIR.parent.parent)))
    assert not offenders, f"Handlers inline encontrados: {offenders}"


def test_no_templates_with_inline_script_blocks():
    offenders = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        if INLINE_SCRIPT.search(text):
            offenders.append(str(path.relative_to(TEMPLATES_DIR.parent.parent)))
    assert not offenders, f"Blocos <script> sem src encontrados: {offenders}"


def test_no_templates_with_inline_style_blocks():
    offenders = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        if INLINE_STYLE.search(text):
            offenders.append(str(path.relative_to(TEMPLATES_DIR.parent.parent)))
    assert not offenders, f"Blocos <style> encontrados: {offenders}"


def test_no_templates_with_inline_style_attributes():
    """R2-4: nenhum atributo style="..." nos templates (usar classes CSS)."""
    offenders = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        if INLINE_STYLE_ATTR.search(text):
            offenders.append(str(path.relative_to(TEMPLATES_DIR.parent.parent)))
    assert not offenders, f'Atributos style="..." encontrados: {offenders}'


def test_base_template_loads_shared_scripts():
    """base.html tem de carregar os scripts partilhados (layout, formulários, i18n)."""
    base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")
    for js in ("js/translations.js", "js/i18n.js", "js/layout.js", "js/forms.js"):
        assert js in base, f"base.html não referencia {js}"


def test_extension_blocks_not_nested_in_content():
    """Os blocos de extensão ``scripts``/``head`` têm de ficar no nível superior.

    A base.html posiciona ``{% block scripts %}`` no fim do ``<body>`` e
    ``{% block head %}`` no ``<head>``. Se um template filho aninhar esses
    blocos dentro do ``content`` (como aconteceu em config/index.html), o
    conteúdo é renderizado duas vezes — uma na posição aninhada e outra na
    posição da base — duplicando scripts e os respetivos listeners.
    """
    block_re = re.compile(r"\{%[-\s]+block\s+(\w+)")
    endblock_re = re.compile(r"\{%[-\s]+endblock")
    offenders = []
    for path in _template_files():
        if path.name == "base.html":
            continue
        depth = 0
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for match in block_re.finditer(line):
                if match.group(1) in ("scripts", "head") and depth > 0:
                    offenders.append(f"{path.name}:{lineno} (profundidade {depth})")
                depth += 1
            depth -= len(endblock_re.findall(line))
    assert not offenders, (
        "Blocos de extensão aninhados dentro de outros blocos "
        "(renderizam duas vezes): " + ", ".join(offenders)
    )


def test_head_scripts_use_defer():
    """Scripts no <head> do base.html têm de usar defer (tradução antes da pintura).

    Sem defer, a página pintava primeiro em PT e só traduzia em
    DOMContentLoaded (flash de conteúdo não traduzido). Os scripts do
    <body> (layout/forms) podem ser síncronos: executam no fim do parse.
    """
    base = (TEMPLATES_DIR / "base.html").read_text(encoding="utf-8")
    head = base.split("</head>", 1)[0]
    offenders = [
        tag.strip()
        for tag in re.findall(r"<script[^>]*>", head, re.IGNORECASE)
        if "src=" in tag and "defer" not in tag
    ]
    assert not offenders, f"Scripts no <head> sem defer: {offenders}"
