# SPDX-License-Identifier: GPL-2.0-only
"""Testes do tema claro/escuro (R2-8).

Cobre o script ``app/static/js/theme.js`` (executado num DOM simulado via
Node), a ordem dos scripts de pré-pintura no ``base.html`` e as chaves i18n
do botão de alternância nos 5 locales.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BASE_HTML = ROOT / "app" / "templates" / "base.html"
THEME_JS = ROOT / "app" / "static" / "js" / "theme.js"
TRANSLATIONS_JS = ROOT / "app" / "static" / "js" / "translations.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_theme_js(node: str, script: dict[str, object], tmp_path) -> dict:
    """Executa ``script`` num DOM simulado com theme.js carregado.

    O harness é gravado num ficheiro ``.js`` temporário (e não passado por
    ``node -e``) porque, no runner Windows, um argumento multi-linha com
    newlines/aspas/backslashes parte-se na linha de comandos e o stdout vem
    vazio. Devolve o stdout como JSON (o harness imprime o resultado).
    """
    harness = f"""
const store = {{}};
// localStorage pode já existir como acessor nativo do Node (>=22), em que a
// atribuição direta falha silenciosamente; defineProperty é determinístico.
Object.defineProperty(globalThis, "localStorage", {{
    value: {{
        getItem: (k) => (k in store ? store[k] : null),
        setItem: (k, v) => {{
            store[k] = String(v);
        }},
    }},
    configurable: true,
    writable: true,
}});
const listeners = {{}};
class FakeNode {{
    constructor() {{
        this.attrs = {{}};
        this.handlers = {{}};
    }}
    setAttribute(name, value) {{
        this.attrs[name] = String(value);
    }}
    getAttribute(name) {{
        return name in this.attrs ? this.attrs[name] : null;
    }}
    addEventListener(ev, fn) {{
        this.handlers[ev] = fn;
    }}
}}
global.document = {{
    documentElement: Object.assign(new FakeNode(), {{
        setAttribute(name, value) {{
            this.attrs[name] = String(value);
        }},
        getAttribute(name) {{
            return name in this.attrs ? this.attrs[name] : null;
        }},
    }}),
    getElementById: (id) => (id === "themeToggle" ? globalThis.__btn : null),
    addEventListener: (ev, fn) => {{
        (listeners[ev] = listeners[ev] || []).push(fn);
    }},
}};
const icon = new FakeNode();
icon.textContent = "";
globalThis.__btn = new FakeNode();
globalThis.__btn.querySelector = (sel) => (sel === ".theme-icon" ? icon : null);
globalThis.__icon = icon;
global.matchMedia = (query) => ({{matches: {json.dumps(bool(script.get("matchDark", False)))}}});
globalThis.fireDOM = () => (listeners["DOMContentLoaded"] || []).forEach((fn) => fn({{}}));
{script.get("extra_setup", "")}
require({json.dumps(str(THEME_JS))});
const fire = (ev) => (listeners[ev] || []).forEach((fn) => fn({{key: "Escape"}}));
const result = {script.get("evaluate")};
console.log(JSON.stringify(result));
"""
    js_file = tmp_path / "theme_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"theme.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_tema_inicial_segue_escolha_manual(node, tmp_path):
    """Com "dark" guardado, o tema inicial é escuro e o botão reflete-o."""
    result = _run_theme_js(
        node,
        {
            "extra_setup": 'localStorage.setItem("theme", "dark");',
            "evaluate": """({
                theme: document.documentElement.getAttribute("data-theme"),
                pressed: globalThis.__btn.getAttribute("aria-pressed"),
                icon: globalThis.__icon.textContent,
            })""",
        },
        tmp_path,
    )
    assert result == {"theme": "dark", "pressed": "true", "icon": "☀️"}


def test_tema_inicial_segue_sistema(node, tmp_path):
    """Sem escolha guardada, a preferência do sistema (dark) aplica-se."""
    result = _run_theme_js(
        node,
        {"matchDark": True, "evaluate": 'document.documentElement.getAttribute("data-theme")'},
        tmp_path,
    )
    assert result == "dark"


def test_tema_inicial_claro_por_defeito(node, tmp_path):
    """Sem escolha guardada e sem preferência escura, o tema é claro."""
    result = _run_theme_js(
        node,
        {"matchDark": False, "evaluate": 'document.documentElement.getAttribute("data-theme")'},
        tmp_path,
    )
    assert result == "light"


def test_alternancia_persiste_e_sincroniza_botao(node, tmp_path):
    """Clicar no botão inverte o tema, persiste e atualiza aria-pressed/ícone."""
    result = _run_theme_js(
        node,
        {
            "evaluate": """(() => {
                fireDOM();
                const before = document.documentElement.getAttribute("data-theme");
                globalThis.__btn.handlers.click();
                const after = document.documentElement.getAttribute("data-theme");
                globalThis.__btn.handlers.click();
                const back = document.documentElement.getAttribute("data-theme");
                return {
                    before,
                    after,
                    back,
                    stored: localStorage.getItem("theme"),
                    pressed: globalThis.__btn.getAttribute("aria-pressed"),
                };
            })()""",
        },
        tmp_path,
    )
    assert result["before"] == "light"
    assert result["after"] == "dark"
    assert result["back"] == "light"
    assert result["stored"] == "light"
    assert result["pressed"] == "false"


def test_base_html_carrega_theme_js_primeiro_e_com_defer():
    """theme.js é o primeiro <script defer> do <head> (tema antes da pintura)."""
    import re

    base = BASE_HTML.read_text(encoding="utf-8")
    head = base.split("</head>", 1)[0]
    scripts = re.findall(r"<script[^>]*>", head, re.IGNORECASE)
    assert scripts, "base.html sem scripts no <head>"
    for tag in scripts:
        assert "defer" in tag, f"Script no <head> sem defer: {tag}"
    assert "js/theme.js" in scripts[0], (
        "theme.js tem de ser o primeiro script defer (pré-pintura do tema)"
    )


def test_botao_tema_presente_com_acessibilidade():
    """O botão de alternância tem id, aria-pressed e rótulo i18n."""
    base = BASE_HTML.read_text(encoding="utf-8")
    assert 'id="themeToggle"' in base
    assert 'aria-pressed="false"' in base
    assert 'data-i18n-aria-label="nav_aria_theme"' in base


def test_chave_tema_existe_nos_cinco_locales():
    """nav_aria_theme definida nos 5 blocos de locale de translations.js."""
    text = TRANSLATIONS_JS.read_text(encoding="utf-8")
    assert text.count("nav_aria_theme:") == 5
