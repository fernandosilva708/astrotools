# SPDX-License-Identifier: GPL-2.0-only
"""Testes do menu móvel acessível ``app/static/js/layout.js``.

O ``layout.js`` (R2-2) gere o menu móvel de ``base.html``: o botão de
alternância sincroniza a classe ``is-open``, ``aria-expanded`` e o ícone, e a
tecla Escape fecha o menu devolvendo o foco ao botão. Estes testes executam o
script num DOM simulado via Node (mesmo padrão de ``tests/test_theme_js.py``).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LAYOUT_JS = ROOT / "app" / "static" / "js" / "layout.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_layout_js(node: str, script: dict[str, object], tmp_path) -> dict:
    """Executa ``script`` num DOM simulado com layout.js carregado.

    O harness é gravado num ficheiro ``.js`` temporário (e não passado por
    ``-e``) porque o conteúdo inclui aspas, newlines e acentos; devolve o
    stdout como JSON (o harness imprime o resultado).
    """
    harness = f"""
const docListeners = {{}};

class FakeNode {{
    constructor(tag) {{
        this.tagName = tag;
        this.attrs = {{}};
        this.classes = new Set();
        this.listeners = {{}};
        this.focused = false;
        this.span = null;
    }}
    get classList() {{
        const self = this;
        return {{
            toggle: (c) => {{
                if (self.classes.has(c)) {{
                    self.classes.delete(c);
                    return false;
                }}
                self.classes.add(c);
                return true;
            }},
            add: (c) => self.classes.add(c),
            remove: (c) => self.classes.delete(c),
            contains: (c) => self.classes.has(c),
        }};
    }}
    setAttribute(name, value) {{
        this.attrs[name] = String(value);
    }}
    getAttribute(name) {{
        return name in this.attrs ? this.attrs[name] : null;
    }}
    addEventListener(ev, fn) {{
        this.listeners[ev] = fn;
    }}
    querySelector(sel) {{
        return sel === "span" ? this.span : null;
    }}
    focus() {{
        this.focused = true;
    }}
}}
globalThis.__makeNode = (tag) => new FakeNode(tag);

const nodes = {{}};
globalThis.__nodes = nodes;
global.document = {{
    getElementById: (id) => nodes[id] || null,
    addEventListener: (ev, fn) => {{
        docListeners[ev] = fn;
    }},
}};
globalThis.__fireDOM = () => {{
    if (docListeners["DOMContentLoaded"]) docListeners["DOMContentLoaded"]();
}};
globalThis.__fireKey = (key) => {{
    if (docListeners["keydown"]) docListeners["keydown"]({{key}});
}};

require({json.dumps(str(LAYOUT_JS))});
{script.get("extra_setup", "")}
const result = {script.get("evaluate")};
console.log(JSON.stringify(result));
"""
    js_file = tmp_path / "layout_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"layout.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _setup_nav():
    """Regista botão e menu no DOM simulado; devolve o código de arranque."""
    return """
__nodes.mobileNavToggle = __makeNode("BUTTON");
__nodes.mobileNavToggle.span = __makeNode("SPAN");
__nodes.mobileNavToggle.span.textContent = "☰";
__nodes.mainNavMenu = __makeNode("NAV");
"""


def test_menu_movel_abre_e_fecha_sincronizando_estado(node, tmp_path):
    """Clicar alterna is-open, aria-expanded e o ícone do botão."""
    result = _run_layout_js(
        node,
        {
            "extra_setup": _setup_nav(),
            "evaluate": """(() => {
                __fireDOM();
                const btn = __nodes.mobileNavToggle;
                const nav = __nodes.mainNavMenu;
                btn.listeners.click();
                const open = {
                    isOpen: nav.classList.contains("is-open"),
                    expanded: btn.getAttribute("aria-expanded"),
                    icon: btn.span.textContent,
                };
                btn.listeners.click();
                const closed = {
                    isOpen: nav.classList.contains("is-open"),
                    expanded: btn.getAttribute("aria-expanded"),
                    icon: btn.span.textContent,
                };
                return {open, closed};
            })()""",
        },
        tmp_path,
    )
    assert result["open"] == {"isOpen": True, "expanded": "true", "icon": "✕"}
    assert result["closed"] == {"isOpen": False, "expanded": "false", "icon": "☰"}


def test_escape_fecha_menu_e_devolve_foco(node, tmp_path):
    """Escape com o menu aberto fecha-o e devolve o foco ao botão."""
    result = _run_layout_js(
        node,
        {
            "extra_setup": _setup_nav(),
            "evaluate": """(() => {
                __fireDOM();
                const btn = __nodes.mobileNavToggle;
                const nav = __nodes.mainNavMenu;
                btn.listeners.click();
                __fireKey("Escape");
                return {
                    isOpen: nav.classList.contains("is-open"),
                    expanded: btn.getAttribute("aria-expanded"),
                    icon: btn.span.textContent,
                    focused: btn.focused,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"isOpen": False, "expanded": "false", "icon": "☰", "focused": True}


def test_escape_com_menu_fechado_e_inofensivo(node, tmp_path):
    """Escape sem o menu aberto não altera o estado nem rouba o foco."""
    result = _run_layout_js(
        node,
        {
            "extra_setup": _setup_nav(),
            "evaluate": """(() => {
                __fireDOM();
                const btn = __nodes.mobileNavToggle;
                __fireKey("Escape");
                return {
                    expanded: btn.getAttribute("aria-expanded"),
                    focused: btn.focused,
                    icon: btn.span.textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"expanded": None, "focused": False, "icon": "☰"}


def test_menu_ausente_nao_provoca_erro(node, tmp_path):
    """Sem botão ou sem menu no DOM, o arranque não falha."""
    result = _run_layout_js(
        node,
        {
            "evaluate": """(() => {
                __fireDOM();
                return {status: "ok"};
            })()"""
        },
        tmp_path,
    )
    assert result == {"status": "ok"}
