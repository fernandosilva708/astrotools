# SPDX-License-Identifier: GPL-2.0-only
"""Teste de regressão do i18n: os 5 locales têm de ter o mesmo conjunto de
chaves e nenhum valor vazio (guarda contra traduções em falta adicionadas
apenas em pt/en)."""

from __future__ import annotations

import ast
import json
import re
from html.parser import HTMLParser
from pathlib import Path

TRANSLATIONS_JS = (
    Path(__file__).resolve().parent.parent / "app" / "static" / "js" / "translations.js"
)

EXPECTED_LOCALES = ("pt", "en", "fr", "it", "de")

# Pares chave-valor completos: chave: 'valor' ou chave: "valor" (o JS usa
# aspas duplas quando o valor contém apóstrofos; valores podem ter escapes).
_PAIR_RE = re.compile(r"""([A-Za-z0-9_]+)\s*:\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")


def _pair_value(match: re.Match[str]) -> str:
    """Devolve o valor de um par chave-valor (aspas duplas ou simples)."""
    double, single = match.group(2), match.group(3)
    return double if double is not None else single


_LOCALE_RE = re.compile(r"^\s{2}(pt|en|fr|it|de):\s*\{", re.M)


def _locale_blocks() -> dict[str, str]:
    """Extrai o texto bruto de cada bloco de locale por correspondência de chavetas."""
    src = TRANSLATIONS_JS.read_text(encoding="utf-8")
    blocks: dict[str, str] = {}
    for match in _LOCALE_RE.finditer(src):
        start = match.end()
        depth = 1
        i = start
        while i < len(src) and depth > 0:
            if src[i] == "{":
                depth += 1
            elif src[i] == "}":
                depth -= 1
            i += 1
        blocks[match.group(1)] = src[start : i - 1]
    return blocks


def test_all_expected_locales_present():
    """Os 5 locales esperados existem no ficheiro de traduções."""
    blocks = _locale_blocks()
    assert set(blocks) == set(EXPECTED_LOCALES)


def test_locales_have_identical_key_sets():
    """Cada locale tem exatamente as mesmas chaves que o locale pt (referência)."""
    blocks = _locale_blocks()
    key_sets = {
        loc: {match.group(1) for match in _PAIR_RE.finditer(block)} for loc, block in blocks.items()
    }
    reference = key_sets["pt"]
    divergent = {
        loc: sorted(reference ^ keys) for loc, keys in key_sets.items() if keys != reference
    }
    assert not divergent, f"Chaves divergentes face ao pt: {divergent}"


def test_no_empty_translation_values():
    """Nenhum valor de tradução está vazio (evita rótulos em branco na UI)."""
    blocks = _locale_blocks()
    empty = {
        loc: [m.group(1) for m in _PAIR_RE.finditer(block) if not _pair_value(m).strip()]
        for loc, block in blocks.items()
    }
    empty = {loc: names for loc, names in empty.items() if names}
    assert not empty, f"Valores de tradução vazios: {empty}"


# Directoria dos templates Jinja.
_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "app" / "templates"

# Atributos data-i18n (e variantes) usados nos templates.
_DATA_I18N_RE = re.compile(r'data-i18n(?:-[a-z]+)?="([^"]+)"')

# Confirmações traduzidas de submissão (forms.js): também têm de existir nos
# 5 locales, caso contrário o utilizador vê a própria chave no diálogo.
_DATA_CONFIRM_I18N_RE = re.compile(r'data-confirm-i18n="([^"]+)"')

# Títulos de página (tab do navegador): cada template define o bloco
# ``title_key`` com a chave traduzida aplicada ao ``<title>`` na base.html.
_TITLE_KEY_RE = re.compile(r"{%\s*block\s+title_key\s*%}\s*([A-Za-z0-9_]+)\s*{%")


def test_template_i18n_keys_exist_in_all_locales():
    """Todas as chaves data-i18n/data-confirm-i18n/title_key dos templates existem nos locales.

    Expressões Jinja dentro do atributo (``{% ... %}``/``{{ ... }}``) são
    ignoradas: resolvem-se em tempo de renderização para chaves simples.
    """
    used: set[str] = set()
    for template in _TEMPLATES_DIR.rglob("*.html"):
        text = template.read_text(encoding="utf-8")
        candidates = (
            _DATA_I18N_RE.findall(text)
            + _DATA_CONFIRM_I18N_RE.findall(text)
            + _TITLE_KEY_RE.findall(text)
        )
        for key in candidates:
            if "{%" in key or "{{" in key:
                continue
            used.add(key)

    blocks = _locale_blocks()
    key_sets = {
        loc: {match.group(1) for match in _PAIR_RE.finditer(block)} for loc, block in blocks.items()
    }
    missing = {loc: sorted(used - keys) for loc, keys in key_sets.items() if used - keys}
    assert not missing, f"Chaves data-i18n em falta nos locales: {missing}"


def test_title_key_nao_e_emitido_como_texto_no_head(client):
    """``title_key`` não vaza como texto visível no ``<head>``.

    Regressão (26/12/2026): a base.html emitia ``{% block title_key %}`` no
    head, escrevendo a chave como nó de texto. O parser do navegador trata
    texto solto no head como fecho do head e move o ``<title>`` e os scripts
    subsequentes para o ``<body>``, deixando a chave visível no topo de todas
    as páginas (e o DOM malformado).
    """
    resp = client.get("/auth/login")
    assert resp.status_code == 200
    head = resp.data.split(b"</head>", 1)[0]
    assert b'data-i18n="page_title_login"' in head
    assert not re.search(rb">\s*page_title_\w+", head), (
        "A chave title_key foi emitida como texto no <head> — remover o "
        "{% block title_key %} da base.html."
    )


# Literais Jinja com texto visível: o scanner HTML ignora expressões ``{{ ... }}``
# (resolvem-se em tempo de renderização), por isso um literal como
# ``{{ 'ficheiros verificados' }}`` ficava invisível à auditoria de i18n e era
# mostrado em PT a todos os idiomas. Heurística: acentuação PT ou duas ou mais
# palavras de 3+ caracteres; códigos técnicos curtos (ex.: ``'ASTAP'``, ``'—'``)
# ficam de fora.
_JINJA_LITERAL_RE = re.compile(r"\{\{\s*'([^']{1,80})'\s*\}\}")
_JINJA_WORD_RE = re.compile(r"[A-Za-zÀ-ÿ]{3,}")
_PT_ACCENT_RE = re.compile(r"[áéíóúàâêôãõçÁÉÍÓÚÀÂÊÔÃÕÇ]")


def test_no_jinja_string_literals_with_visible_text():
    """Nenhum literal Jinja ``{{ 'texto' }}`` contém texto visível por traduzir.

    Textos assim devem ser marcados com ``data-i18n`` (com a chave existente)
    ou ter a chave criada nos 5 locales; caso contrário o utilizador vê PT
    independentemente do idioma.
    """
    offenders: list[str] = []
    for template in _TEMPLATES_DIR.rglob("*.html"):
        text = template.read_text(encoding="utf-8")
        for n, line in enumerate(text.splitlines(), 1):
            for match in _JINJA_LITERAL_RE.finditer(line):
                val = match.group(1)
                words = _JINJA_WORD_RE.findall(val)
                if _PT_ACCENT_RE.search(val) or len(words) >= 2:
                    offenders.append(f"{template.name}:{n}: {{{{ {val!r} }}}}")
    assert not offenders, "Literais Jinja com texto visível por traduzir:\n" + "\n".join(offenders)


# Atributos com texto PT mas sem variante i18n: o motor de i18n só traduz o
# que está marcado. placeholder aceita a variante genérica (data-i18n num
# INPUT/TEXTAREA com placeholder define el.placeholder no i18n.js);
# aria-label/title/alt exigem a variante específica.
_I18N_ATTR_VARIANTS = {
    "placeholder": ("data-i18n", "data-i18n-placeholder"),
    "aria-label": ("data-i18n-aria-label",),
    "title": ("data-i18n-title",),
    "alt": ("data-i18n-alt",),
}

# Texto traduzível: acentuação PT ou 2+ palavras. Valores técnicos (caminhos
# "/home/...", fusos "Europe/Lisbon", exemplos com dígitos "M31 ...") ficam
# de fora — não são texto de interface.
_ATTR_WORD_RE = re.compile(r"[A-Za-zÀ-ÿ]{2,}")


def _attr_value_is_translatable(value: str) -> bool:
    """True se o valor do atributo é texto de interface por traduzir."""
    if _PT_ACCENT_RE.search(value):
        return True
    if "/" in value or any(ch.isdigit() for ch in value):
        return False
    return len(_ATTR_WORD_RE.findall(value)) >= 2


class _AttrI18nScanner(HTMLParser):
    """Procura atributos com texto de interface sem variante i18n."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.missing: list[str] = []
        self._file = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        present = dict(attrs)
        for attr, variants in _I18N_ATTR_VARIANTS.items():
            value = present.get(attr)
            if not value or value.startswith("{") or not _attr_value_is_translatable(value):
                continue
            if not any(variant in present for variant in variants):
                self.missing.append(f'{self._file}:{self.getpos()[0]}: <{tag} {attr}="{value}">')


def test_accented_attributes_have_i18n_variant():
    """Todo atributo placeholder/aria-label/title/alt com texto PT tem variante i18n.

    Sem a variante, o atributo fica em PT independentemente do idioma
    (ex.: aria-label="Novo título" numa página EN). Foi o caso dos três
    campos de edição em lote da galeria, corrigido a 25/12/2026. A heurística
    cobre acentuação PT e texto de 2+ palavras (ex.: "Novo alvo", que não tem
    acento mas é texto de interface).
    """
    scanner = _AttrI18nScanner()
    for template in _TEMPLATES_DIR.rglob("*.html"):
        scanner._file = template.name
        scanner.feed(template.read_text(encoding="utf-8"))
        scanner.reset()
    assert not scanner.missing, "Atributos com texto PT sem variante i18n:\n" + "\n".join(
        scanner.missing
    )


# Scripts partilhados (traduções dinâmicas via t()); o próprio ficheiro de
# traduções é excluído para não ler as definições como utilizações.
_JS_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "js"

# Chamadas t("chave")/t('chave') com limite de palavra antes do t.
_T_CALL_RE = re.compile(r"""\bt\(\s*(?:"([A-Za-z0-9_]+)"|'([A-Za-z0-9_]+)')""")


def test_js_translation_keys_exist_in_all_locales():
    """Todas as chaves usadas via t() nos JS existem em todos os locales."""
    used: set[str] = set()
    for js in _JS_DIR.glob("*.js"):
        if js.name == "translations.js":
            continue
        text = js.read_text(encoding="utf-8")
        for match in _T_CALL_RE.finditer(text):
            used.add(match.group(1) or match.group(2))

    blocks = _locale_blocks()
    key_sets = {
        loc: {m.group(1) for m in _PAIR_RE.finditer(block)} for loc, block in blocks.items()
    }
    missing = {loc: sorted(used - keys) for loc, keys in key_sets.items() if used - keys}
    assert not missing, f"Chaves t() em falta nos locales: {missing}"


# Mensagens flash traduzíveis (flash_i18n nas rotas Python): a chave tem de
# existir nos 5 locales, caso contrário o motor i18n mantém a fallback PT.
_APP_DIR = Path(__file__).resolve().parent.parent / "app"

_FLASH_I18N_RE = re.compile(r"""flash_i18n\(\s*(?:"([A-Za-z0-9_]+)"|'([A-Za-z0-9_]+)')""")


def test_flash_i18n_keys_exist_in_all_locales():
    """Todas as chaves flash_i18n() das rotas existem em todos os locales."""
    used: set[str] = set()
    for py in _APP_DIR.rglob("*.py"):
        for match in _FLASH_I18N_RE.finditer(py.read_text(encoding="utf-8")):
            used.add(match.group(1) or match.group(2))

    blocks = _locale_blocks()
    key_sets = {
        loc: {m.group(1) for m in _PAIR_RE.finditer(block)} for loc, block in blocks.items()
    }
    missing = {loc: sorted(used - keys) for loc, keys in key_sets.items() if used - keys}
    assert not missing, f"Chaves flash_i18n em falta nos locales: {missing}"


def test_message_pt_dicts_keys_exist_in_all_locales():
    """As chaves dos dicionários de fallback PT existem em todos os locales.

    As rotas emitem estas chaves dinamicamente (``flash_i18n(key, ...)``), pelo
    que o regex de ``flash_i18n("literal")`` não as apanha: a validação é feita
    aqui diretamente sobre ``_PASSWORD_MESSAGE_PT`` e ``_VALIDATION_MESSAGE_PT``.
    """
    from app.config.routes import _VALIDATION_MESSAGE_PT
    from app.security import _PASSWORD_MESSAGE_PT

    blocks = _locale_blocks()
    key_sets = {
        loc: {m.group(1) for m in _PAIR_RE.finditer(block)} for loc, block in blocks.items()
    }
    for nome, diccionario in (
        ("password", _PASSWORD_MESSAGE_PT),
        ("config", _VALIDATION_MESSAGE_PT),
    ):
        for loc, keys in key_sets.items():
            missing = sorted(set(diccionario) - keys)
            assert not missing, f"Chaves {nome} em falta no locale {loc}: {missing}"


# Serviços que emitem chaves i18n dinamicamente (razões/rótulos de veredictos
# e fases lunares): os literais são procurados diretamente na fonte. Os
# prefixes cobrem as chaves de tradução usadas pelos serviços; nomes de
# campos de payload (ex.: ``age_days``) ficam de fora.
_SERVICE_KEY_RE = re.compile(
    r"""['"]((?:tonight|moon_phase|health|weather|generic|nav|dash|page_title)_[a-z0-9_]+)['"]"""
)
_TONIGHT_SERVICE = Path(__file__).resolve().parent.parent / "app" / "tonight" / "service.py"
_HEALTH_SERVICE = Path(__file__).resolve().parent.parent / "app" / "health" / "service.py"


def test_service_i18n_keys_exist_in_all_locales():
    """As chaves i18n dos serviços tonight/health existem em todos os locales.

    Estas chaves são emitidas via dicts (``i18n_reason``) e tabelas
    (``_VERDICT_LABELS``, ``_MOON_PHASES``), pelo que o regex de
    ``flash_i18n("literal")`` não as apanha.
    """
    used: set[str] = set()
    for service in (_TONIGHT_SERVICE, _HEALTH_SERVICE):
        used.update(_SERVICE_KEY_RE.findall(service.read_text(encoding="utf-8")))

    blocks = _locale_blocks()
    key_sets = {
        loc: {m.group(1) for m in _PAIR_RE.finditer(block)} for loc, block in blocks.items()
    }
    missing = {loc: sorted(used - keys) for loc, keys in key_sets.items() if used - keys}
    assert not missing, f"Chaves de serviços em falta nos locales: {missing}"


def test_quality_label_keys_exist_in_all_locales():
    """As chaves i18n dos rótulos de seeing/transparência existem nos 5 locales.

    Os rótulos PT (``SEEING_KEYS``/``TRANSPARENCY_KEYS`` em
    ``app/weather/quality.py``) são emitidos como ``*_key`` nos payloads de
    meteorologia e do painel; a interface traduz a chave quando disponível.
    """
    from app.weather.quality import SEEING_KEYS, TRANSPARENCY_KEYS

    used = set(SEEING_KEYS.values()) | set(TRANSPARENCY_KEYS.values())
    assert len(used) == 6, f"mapeamento de rótulos inesperado: {used}"

    blocks = _locale_blocks()
    key_sets = {
        loc: {m.group(1) for m in _PAIR_RE.finditer(block)} for loc, block in blocks.items()
    }
    missing = {loc: sorted(used - keys) for loc, keys in key_sets.items() if used - keys}
    assert not missing, f"chaves de qualidade em falta nos locales: {missing}"


# Respostas JSON que expõem um error_key para o cliente traduzir (ex.:
# jsonify({"error": "...", "error_key": "..."})): o literal tem de existir
# nos 5 locales, caso contrário o cliente mostra a própria chave.
_APP_DIR = Path(__file__).resolve().parent.parent / "app"
_ERROR_KEY_RE = re.compile(r"""error_key["']?\s*[:=]\s*["']([a-z0-9_]+)["']""")


def test_error_keys_exist_in_all_locales():
    """Todos os error_key das rotas JSON existem nos 5 locales."""
    used: set[str] = set()
    for py_file in _APP_DIR.rglob("*.py"):
        used.update(_ERROR_KEY_RE.findall(py_file.read_text(encoding="utf-8")))

    blocks = _locale_blocks()
    key_sets = {
        loc: {m.group(1) for m in _PAIR_RE.finditer(block)} for loc, block in blocks.items()
    }
    missing = {loc: sorted(used - keys) for loc, keys in key_sets.items() if used - keys}
    assert not missing, f"error_keys em falta nos locales: {missing}"


def test_flash_i18n_dict_renders_translatable_span(app, client):
    """Uma flash em dict (flash_i18n) renderiza span com data-i18n, vars e fallback.

    Garante o ramo novo da base.html: sem JS o utilizador vê a fallback PT;
    com JS o motor i18n traduz a chave interpolando as variáveis.
    """
    with client.session_transaction() as sess:
        sess["_flashes"] = [
            [
                "info",
                {"key": "dash_tonight", "vars": {"nome": "Mundo"}, "fallback": "Texto visível"},
            ]
        ]
    resp = client.get("/auth/login")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'data-i18n="dash_tonight"' in html
    assert "Texto visível" in html
    # O atributo data-i18n-vars tem de ser JSON válido: tojson escapa ' mas
    # não ", pelo que o atributo usa aspas simples (regressão de quoting).
    # Podem existir outros atributos i18n na página, daí findall + membership.
    found = [json.loads(m) for m in re.findall(r"data-i18n-vars='([^']+)'", html)]
    assert {"nome": "Mundo"} in found


# Guarda contra chaves de tradução mortas: uma chave definida no locale pt mas
# nunca referida por um template (data-i18n*/title_key), por um JS (t("chave")
# ou translate("chave", ...)) nem por Python (constante string, p.ex.
# flash_i18n/error_key/i18n_reason) é peso morto em todos os 5 locales. Foi o
# que aconteceu com 20 chaves de designs antigos (weather_clear, obs_target,
# dash_upload_image, ...) removidas a 25/12/2026; este teste impede que voltem
# a acumular-se.
_USED_KEY_MIN_LEN = 3  # tokens mais curtos em atributos são ruído (ex.: "a", "x")


def _collect_used_translation_keys() -> set[str]:
    """Recolhe todas as chaves de tradução referidas por templates, JS e Python."""
    used: set[str] = set()
    templates_dir = Path(__file__).resolve().parent.parent / "app" / "templates"
    js_dir = Path(__file__).resolve().parent.parent / "app" / "static" / "js"
    app_dir = Path(__file__).resolve().parent.parent / "app"

    # Templates: valores de data-i18n* / data-confirm-i18n (ignora data-i18n-vars,
    # que leva JSON) e blocos title_key. Expressões Jinja condicionais
    # (data-i18n="{% if %}a{% else %}b{% endif %}") deixam as duas chaves à
    # vista como tokens, pelo que basta extrair todos os identificadores.
    for template in templates_dir.rglob("*.html"):
        src = template.read_text(encoding="utf-8")
        for attr in re.finditer(r'data-(?:i18n(?:-[a-z-]+)?|confirm-i18n)="([^"]*)"', src):
            if attr.group(0).startswith("data-i18n-vars"):
                continue
            used.update(re.findall(rf"[A-Za-z0-9_]{{{_USED_KEY_MIN_LEN},}}", attr.group(1)))
        used.update(re.findall(r"{%\s*block\s+title_key\s*%}\s*([A-Za-z0-9_]+)\s*{% endblock", src))

    # JS: chamadas t("chave")/t('chave') com chave literal, e do wrapper
    # defensivo translate("chave", ...) usado por backup_db_snapshots.js
    # (que recorre a um fallback PT quando a chave falta no locale ativo).
    for js in js_dir.glob("*.js"):
        if js.name == "translations.js":
            continue
        used.update(
            re.findall(
                r"""\b(?:t|translate)\(\s*["']([A-Za-z0-9_]+)["']""",
                js.read_text(encoding="utf-8"),
            )
        )

    # Python: qualquer constante string que seja uma chave definida (cobre
    # flash_i18n, error_key, i18n_reason, tabelas de mapeamento e dicts PT).
    for py in app_dir.rglob("*.py"):
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - ficheiros de app são sempre válidos
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                used.add(node.value)

    return used


def test_no_unused_translation_keys():
    """Nenhuma chave definida no locale pt fica sem consumidor (chave morta).

    Uma chave só é viva se for referida por um template, por um JS via ``t()``
    ou por uma constante Python. Caso contrário é peso morto em todos os 5
    locales e deve ser removida (ou ter o consumidor ligado).
    """
    defined = {m.group(1) for m in _PAIR_RE.finditer(_locale_blocks()["pt"])}
    used = _collect_used_translation_keys()
    dead = sorted(defined - used)
    assert not dead, (
        "chaves de tradução mortas (definidas mas nunca usadas) — removê-las dos "
        f"5 locales ou ligar-lhes um consumidor: {dead}"
    )


# Elementos void: não têm texto filho nem empilham na pilha de tags.
_VOID_ELEMENTS = {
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


class _I18nDynamicTextParser(HTMLParser):
    """Deteção de conteúdo Jinja dentro de elementos com chave ``data-i18n`` simples.

    O motor i18n do cliente (``app/static/js/i18n.js``) substitui o primeiro nó
    de texto de um elemento ``data-i18n`` pelo valor da chave. Se a chave for
    simples (não uma expressão Jinja) e o texto directo do elemento contiver
    ``{{ ... }}``, essa parte dinâmica é apagada ao trocar de idioma — foi o
    que aconteceu com o contador de alvos em ``config/catalog.html``
    (``Alvos no Catálogo ({{ objects|length }})``), corrigido a 25/12/2026.
    Conteúdo dinâmico legítimo vive fora do elemento traduzível (irmão) ou usa
    ``data-i18n-vars`` com placeholders ``{nome}`` no valor da chave.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.offenders: list[str] = []
        # Pilha de (tag, chave_i18n_simples_ou_None); o topo é o elemento dono
        # do próximo bloco de texto.
        self.stack: list[tuple[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        attrd = dict(attrs)
        key = attrd.get("data-i18n")
        simple = key is not None and "{{" not in key and "{%" not in key
        # ``textarea`` com atributo ``placeholder``: o motor i18n traduz só o
        # placeholder (i18n.js, ramo TEXTAREA), nunca o conteúdo — o texto
        # interno (ex.: as notas editáveis) fica intacto e não é offending.
        if tag == "textarea" and attrd.get("placeholder") is not None:
            simple = False
        self.stack.append((tag, key if simple else None))

    def handle_startendtag(self, tag: str, attrs) -> None:
        # Elementos void/autofechados não têm texto filho.
        pass

    def handle_data(self, data: str) -> None:
        if not self.stack:
            return
        _tag, key = self.stack[-1]
        if key is not None and "{{" in data:
            self.offenders.append(
                f'linha {self.getpos()[0]}: <{_tag} data-i18n="{key}"> '
                f"tem conteúdo Jinja no texto traduzível"
            )

    def handle_endtag(self, tag: str) -> None:
        if tag in [t for t, _ in self.stack]:
            while self.stack and self.stack.pop()[0] != tag:
                pass


def test_i18n_dynamic_parser_excepcao_textarea_placeholder():
    """Unitários do parser: ``textarea`` com placeholder é exceção legítima.

    O motor i18n traduz só o placeholder de um ``textarea`` com atributo
    ``placeholder`` (ramo TEXTAREA em i18n.js), pelo que o conteúdo interno
    (notas editáveis) não é apagado na troca de idioma. Elementos comuns
    continuam a ser offending quando têm Jinja no texto traduzível.
    """
    parser = _I18nDynamicTextParser()
    parser.feed(
        '<textarea name="notes" placeholder="Notas..." '
        'data-i18n="obs_notes_placeholder">{{ obs.notes }}</textarea>'
    )
    parser.close()
    assert parser.offenders == []

    # Sem placeholder o motor cai no ramo genérico (substitui o 1.º nó de
    # texto) — nesse caso o conteúdo Jinja é offending e tem de ser apanhado.
    parser_no_ph = _I18nDynamicTextParser()
    parser_no_ph.feed(
        '<textarea name="notes" data-i18n="obs_notes_placeholder">{{ obs.notes }}</textarea>'
    )
    parser_no_ph.close()
    assert len(parser_no_ph.offenders) == 1

    parser2 = _I18nDynamicTextParser()
    parser2.feed('<p data-i18n="titulo">{{ contador }} itens</p>')
    parser2.close()
    assert len(parser2.offenders) == 1


def test_no_dynamic_content_in_simple_i18n_elements():
    """Elementos com chave ``data-i18n`` simples não têm conteúdo Jinja no texto.

    O motor i18n substitui o primeiro nó de texto pelo valor da chave; um
    ``{{ ... }}`` nesse texto (ex.: um contador) desaparece na tradução. O
    conteúdo dinâmico deve ser irmão do elemento traduzível ou usar
    ``data-i18n-vars``. Guarda contra a regressão do contador do catálogo.
    """
    offenders: list[str] = []
    for template in sorted(_TEMPLATES_DIR.rglob("*.html")):
        parser = _I18nDynamicTextParser()
        parser.feed(template.read_text(encoding="utf-8"))
        parser.close()
        for msg in parser.offenders:
            offenders.append(f"{template.name}: {msg}")
    assert not offenders, f"Conteúdo dinâmico em elementos data-i18n: {offenders}"
