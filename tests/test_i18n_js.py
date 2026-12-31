# SPDX-License-Identifier: GPL-2.0-only
"""Testes do motor de traduções ``app/static/js/i18n.js`` (R2-i18n).

O ``i18n.js`` é o motor central de traduções do lado do cliente: a função
``t(key, vars)`` com fallback opcional e interpolação de ``{nome}``, a
tradução de elementos via ``data-i18n`` (com variantes de atributos de
acessibilidade) e a troca de idioma por delegação de cliques. Estes testes
executam o script num DOM simulado via Node (mesmo padrão de
``tests/test_theme_js.py``).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
I18N_JS = ROOT / "app" / "static" / "js" / "i18n.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_i18n_js(node: str, script: dict[str, object], tmp_path) -> object:
    """Executa ``script`` num DOM simulado com i18n.js carregado.

    O harness é gravado num ficheiro ``.js`` temporário (e não passado por
    ``-e``) porque o conteúdo inclui aspas, newlines e acentos; o i18n.js é
    carregado com ``vm.runInThisContext`` para que as declarações de função
    fiquem acessíveis ao script de avaliação. Devolve o stdout como JSON.
    """
    harness = f"""
const fs = require("fs");
const vm = require("vm");
const store = {{}};
// localStorage e navigator podem já existir como acessores nativos do Node
// (>=21/22), em que a atribuição direta falha silenciosamente e o código
// fica dependente do locale do sistema (os runners Windows/EN liam "en").
// defineProperty sobrepõe qualquer variante de forma determinística.
Object.defineProperty(globalThis, "localStorage", {{
    value: {{
        getItem: (k) => (k in store ? store[k] : null),
        setItem: (k, v) => {{
            store[k] = String(v);
        }},
        removeItem: (k) => {{
            delete store[k];
        }},
    }},
    configurable: true,
    writable: true,
}});
Object.defineProperty(globalThis, "navigator", {{
    value: {{ language: {json.dumps(str(script.get("navigatorLanguage", "pt-PT")))} }},
    configurable: true,
    writable: true,
}});
global.Node = {{ TEXT_NODE: 3 }};
let reloadCount = 0;
global.location = {{ reload: () => {{ reloadCount += 1; }} }};

class FakeNode {{
    constructor(tag, attrs) {{
        this.tagName = tag || "DIV";
        this.attrs = Object.assign({{}}, attrs || {{}});
        this.childNodes = [];
        this.placeholder = null;
        this.text = "";
    }}
    setAttribute(name, value) {{
        this.attrs[name] = String(value);
    }}
    getAttribute(name) {{
        return name in this.attrs ? this.attrs[name] : null;
    }}
    prepend(node) {{
        this.childNodes.unshift(node);
    }}
    closest(sel) {{
        if (sel === "a[data-lang]" && this.tagName === "A" && "data-lang" in this.attrs) {{
            return this;
        }}
        return null;
    }}
}}
function textNode(value) {{
    return {{ nodeType: 3, textContent: value }};
}}

const elements = [];
function addElement(tag, attrs, ...children) {{
    const el = new FakeNode(tag, attrs);
    el.childNodes = children;
    elements.push(el);
    return el;
}}
globalThis.__addElement = addElement;
globalThis.__textNode = textNode;
globalThis.__reloadCount = () => reloadCount;
globalThis.__listeners = {{}};

global.document = {{
    documentElement: new FakeNode("HTML"),
    addEventListener: (ev, fn) => {{
        globalThis.__listeners[ev] = fn;
    }},
    createTextNode: (value) => textNode(value),
    querySelectorAll: (sel) => {{
        const attr = sel.replace(/^\\[|\\]$/g, "");
        return elements.filter((el) => attr in el.attrs);
    }},
}};

global.TRANSLATIONS = {{
    pt: {{
        hello: "Olá",
        greeting: "Olá {{nome}}!",
        keep: "manter {{x}}",
        proto: "valor {{toString}}",
    }},
    en: {{ hello: "Hello", greeting: "Hello {{nome}}!" }},
}};

vm.runInThisContext(fs.readFileSync({json.dumps(str(I18N_JS))}, "utf8"));
globalThis.__fire = (ev, event) => {{
    const fn = globalThis.__listeners[ev];
    if (fn) fn(event);
}};
const result = {script.get("evaluate")};
console.log(JSON.stringify(result));
"""
    js_file = tmp_path / "i18n_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"i18n.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_t_chave_conhecida_e_desconhecida(node, tmp_path):
    """Chave conhecida traduz; chave desconhecida devolve a própria chave."""
    result = _run_i18n_js(
        node,
        {"evaluate": '({known: t("hello"), unknown: t("chave_inexistente")})'},
        tmp_path,
    )
    assert result == {"known": "Olá", "unknown": "chave_inexistente"}


def test_t_fallback_string(node, tmp_path):
    """Segundo argumento string: usado só quando a chave não existe."""
    result = _run_i18n_js(
        node,
        {
            "evaluate": """({
                missing: t("chave_inexistente", "Texto PT"),
                known: t("hello", "Texto PT"),
            })"""
        },
        tmp_path,
    )
    assert result == {"missing": "Texto PT", "known": "Olá"}


def test_t_interpolacao_marcadores(node, tmp_path):
    """Marcadores {nome} são substituídos; ausentes ficam; valores viram string."""
    result = _run_i18n_js(
        node,
        {
            "evaluate": """({
                interp: t("greeting", {nome: "Ana"}),
                kept: t("keep", {outro: "x"}),
                coerced: t("greeting", {nome: 42}),
            })"""
        },
        tmp_path,
    )
    assert result == {"interp": "Olá Ana!", "kept": "manter {x}", "coerced": "Olá 42!"}


def test_t_interpolacao_protege_prototipo(node, tmp_path):
    """Marcadores que colidem com propriedades do protótipo não são interpolados."""
    result = _run_i18n_js(
        node,
        {"evaluate": 't("proto", {})'},
        tmp_path,
    )
    assert result == "valor {toString}"


def test_translate_key_com_vars_validas_e_invalidas(node, tmp_path):
    """data-i18n-vars JSON interpolate; JSON inválido degrada para o valor bruto."""
    result = _run_i18n_js(
        node,
        {
            "evaluate": """(() => {
                const elOk = __addElement("SPAN", {"data-i18n-vars": '{"nome": "Ana"}'});
                const vOk = translateKey(elOk, "greeting", TRANSLATIONS.pt);
                const elBad = __addElement("SPAN", {"data-i18n-vars": '{invalido'});
                const vBad = translateKey(elBad, "greeting", TRANSLATIONS.pt);
                return {vOk, vBad};
            })()"""
        },
        tmp_path,
    )
    assert result == {"vOk": "Olá Ana!", "vBad": "Olá {nome}!"}


def test_apply_translations_texto_input_e_option(node, tmp_path):
    """data-i18n atualiza texto, placeholder de INPUT e texto de OPTION."""
    result = _run_i18n_js(
        node,
        {
            "evaluate": """(() => {
                const span = __addElement("SPAN", {"data-i18n": "hello"}, __textNode("XXX"));
                const input = __addElement("INPUT", {"data-i18n": "hello", placeholder: "XXX"});
                input.type = "text";
                const opt = __addElement("OPTION", {"data-i18n": "hello"});
                applyTranslations();
                return {
                    spanText: span.childNodes[0].textContent,
                    inputPlaceholder: input.placeholder,
                    optText: opt.text,
                };
            })()"""
        },
        tmp_path,
    )
    assert result == {"spanText": "Olá", "inputPlaceholder": "Olá", "optText": "Olá"}


def test_apply_translations_sem_no_texto_insere_no_inicio(node, tmp_path):
    """Elemento sem nó de texto recebe o valor traduzido via prepend."""
    result = _run_i18n_js(
        node,
        {
            "evaluate": """(() => {
                const el = __addElement("SPAN", {"data-i18n": "hello"});
                applyTranslations();
                return {
                    count: el.childNodes.length,
                    text: el.childNodes[0].textContent,
                    type: el.childNodes[0].nodeType,
                };
            })()"""
        },
        tmp_path,
    )
    assert result == {"count": 1, "text": "Olá", "type": 3}


def test_apply_translations_variantes_de_atributo(node, tmp_path):
    """data-i18n-aria-label/title/alt traduzem atributos com as suas vars."""
    result = _run_i18n_js(
        node,
        {
            "evaluate": """(() => {
                const btn = __addElement("BUTTON", {
                    "data-i18n-aria-label": "hello",
                    "data-i18n-title": "greeting",
                    "data-i18n-alt": "hello",
                    "data-i18n-vars": '{"nome": "Ana"}',
                });
                applyTranslations();
                return {
                    aria: btn.getAttribute("aria-label"),
                    title: btn.getAttribute("title"),
                    alt: btn.getAttribute("alt"),
                };
            })()"""
        },
        tmp_path,
    )
    assert result == {"aria": "Olá", "title": "Olá Ana!", "alt": "Olá"}


def test_get_language_prioridade_e_fallbacks(node, tmp_path):
    """localStorage tem prioridade; sem ele usa navigator; sem ambos, 'pt'."""
    result = _run_i18n_js(
        node,
        {
            "evaluate": """(() => {
                const fromNavigator = getLanguage();
                localStorage.setItem("language", "en");
                const fromStorage = getLanguage();
                navigator.language = "";
                localStorage.removeItem("language");
                const fallback = getLanguage();
                return {fromNavigator, fromStorage, fallback};
            })()"""
        },
        tmp_path,
    )
    assert result == {"fromNavigator": "pt", "fromStorage": "en", "fallback": "pt"}


def test_set_language_valido_e_invalido(node, tmp_path):
    """Idioma desconhecido é ignorado; idioma válido persiste, aplica e recarrega."""
    result = _run_i18n_js(
        node,
        {
            "evaluate": """(() => {
                setLanguage("xx");
                const afterInvalid = {
                    stored: localStorage.getItem("language"),
                    reloads: __reloadCount(),
                };
                setLanguage("en");
                return {
                    afterInvalid,
                    stored: localStorage.getItem("language"),
                    reloads: __reloadCount(),
                    lang: document.documentElement.lang,
                };
            })()"""
        },
        tmp_path,
    )
    assert result == {
        "afterInvalid": {"stored": None, "reloads": 0},
        "stored": "en",
        "reloads": 1,
        "lang": "en",
    }


def test_troca_de_idioma_por_delegacao_de_clique(node, tmp_path):
    """Clique em a[data-lang] troca o idioma; outros alvos são ignorados."""
    result = _run_i18n_js(
        node,
        {
            "evaluate": """(() => {
                const link = __addElement("A", {"data-lang": "en"});
                let prevented = false;
                __fire("click", {target: link, preventDefault: () => { prevented = true; }});
                const other = __addElement("DIV", {});
                let otherPrevented = false;
                __fire("click", {
                    target: other,
                    preventDefault: () => { otherPrevented = true; },
                });
                return {
                    prevented,
                    stored: localStorage.getItem("language"),
                    reloads: __reloadCount(),
                    otherPrevented,
                };
            })()"""
        },
        tmp_path,
    )
    assert result == {"prevented": True, "stored": "en", "reloads": 1, "otherPrevented": False}


def test_idioma_browser_nao_suportado_recua_para_pt(node, tmp_path):
    """Browser em locale não suportado (ex.: es) não devolve chaves cruas em t()."""
    result = _run_i18n_js(
        node,
        {
            "navigatorLanguage": "es-ES",
            "evaluate": "({lang: getLanguage(), hello: t('hello'), fallback: t('x', 'PT')})",
        },
        tmp_path,
    )
    assert result == {"lang": "pt", "hello": "Olá", "fallback": "PT"}


def test_localstorage_invalido_ignorado_em_favor_do_browser(node, tmp_path):
    """Valor inválido em localStorage não bloqueia o idioma detetado no browser."""
    result = _run_i18n_js(
        node,
        {
            "navigatorLanguage": "en-GB",
            "evaluate": """(() => {
                localStorage.setItem("language", "zz");
                return {lang: getLanguage(), hello: t("hello")};
            })()""",
        },
        tmp_path,
    )
    assert result == {"lang": "en", "hello": "Hello"}
