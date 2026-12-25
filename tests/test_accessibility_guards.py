# SPDX-License-Identifier: GPL-2.0-only
"""Testes de guarda de acessibilidade nos templates.

Fixa o estado acessível alcançado nas auditorias de 25/12/2026 para que não
regressem: todos os ``<img>`` com ``alt``, todos os ``<button>`` com nome
acessível (``data-i18n`` ou ``aria-label``), todos os ``<th>`` com ``scope``
e todos os campos de formulário (``input``/``select``/``textarea``, exceto
``hidden``) dentro de ``<label>`` ou com ``aria-label``/``aria-labelledby``.
Os campos com valores dinâmicos (títulos de imagens, nomes de alvos) usam
``aria-label`` com interpolação Jinja — aceitável por serem dados, não texto
da interface (mesmo critério das ``str(exc)`` de validação).
"""

import re
from html.parser import HTMLParser
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "app" / "templates"

# Elementos void: não empilham na pilha de tags.
VOID_ELEMENTS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}

# Campos de formulário sujeitos à regra do label.
FORM_FIELDS = {"input", "select", "textarea"}

IMG_TAG = re.compile(r"<img\b[^>]*>", re.IGNORECASE | re.DOTALL)
BUTTON_TAG = re.compile(r"<button\b[^>]*>", re.IGNORECASE | re.DOTALL)
TH_OPEN = re.compile(r"<th\b[^>]*>", re.IGNORECASE | re.DOTALL)


def _template_files():
    return sorted(TEMPLATES_DIR.rglob("*.html"))


def _rel(path: Path) -> str:
    return str(path.relative_to(TEMPLATES_DIR.parent.parent))


class _FieldAccessibilityParser(HTMLParser):
    """Verifica se cada campo de formulário tem label associada ou aria-label."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.offenders: list[str] = []

    def _check_field(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrd = dict(attrs)
        if tag not in FORM_FIELDS:
            return
        # Inputs hidden (CSRF, ids) não precisam de nome acessível.
        if tag == "input" and attrd.get("type") == "hidden":
            return
        has_aria = "aria-label" in attrd or "aria-labelledby" in attrd
        if not has_aria and "label" not in self.stack:
            self.offenders.append(f"linha {self.getpos()[0]}: <{tag}> sem label/aria-label")

    def handle_starttag(self, tag: str, attrs) -> None:
        self._check_field(tag, attrs)
        if tag not in VOID_ELEMENTS:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs) -> None:
        self._check_field(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.stack:
            # Desempilha até ao par (defensivo contra desníveis de Jinja).
            while self.stack and self.stack.pop() != tag:
                pass


def test_all_images_have_alt():
    """Todo <img> tem de ter atributo alt (vazio é aceite só se decorativo)."""
    offenders = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        for tag in IMG_TAG.findall(text):
            if "alt=" not in tag.lower():
                offenders.append(f"{_rel(path)}: {tag[:80]}")
    assert not offenders, f"<img> sem alt: {offenders}"


def test_all_buttons_have_accessible_name():
    """Todo <button> tem de ter data-i18n (texto traduzível) ou aria-label."""
    offenders = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        for tag in BUTTON_TAG.findall(text):
            lowered = tag.lower()
            if "data-i18n=" not in lowered and "aria-label" not in lowered:
                offenders.append(f"{_rel(path)}: {tag[:80]}")
    assert not offenders, f"<button> sem nome acessível: {offenders}"


def test_all_table_headers_have_scope():
    """Todo <th> tem de ter scope (col/row) para leitores de ecrã."""
    offenders = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        for tag in TH_OPEN.findall(text):
            if "scope=" not in tag.lower():
                offenders.append(f"{_rel(path)}: {tag[:80]}")
    assert not offenders, f"<th> sem scope: {offenders}"


def test_all_form_fields_have_labels():
    """Campos de formulário visíveis têm <label> ou aria-label associada."""
    offenders = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        parser = _FieldAccessibilityParser()
        parser.feed(text)
        parser.close()
        if parser.offenders:
            offenders.append(f"{_rel(path)}: {parser.offenders}")
    assert not offenders, f"Campos sem label acessível: {offenders}"


def test_no_malformed_attribute_quotes():
    """Guarda do typo `method="post""` (aspas extra após valor de atributo)."""
    offenders = []
    # Um valor de atributo fechado seguido de outra aspa imediata (com
    # espaços opcionais) é sintaxe malformada; `=""` sozinho é legítimo.
    pattern = re.compile(r'=\s*"[^"]*"\s*"', re.IGNORECASE)
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        for match in pattern.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            offenders.append(f"{_rel(path)}:{line}: {match.group(0)!r}")
    assert not offenders, f"Aspas malformadas em atributos: {offenders}"
