# SPDX-License-Identifier: GPL-2.0-only
"""Testes da página de configurações ``app/static/js/config-page.js``.

O ``config-page.js`` (R2-2 movido do ``<script>`` interno; i18n com
``error_key``) testa a ligação à API do Astrometry.net com DOM seguro
(``textContent``) e estado ``aria-busy``. Estes testes executam o script num
DOM e ``fetch`` simulados via Node (mesmo padrão de ``tests/test_weather_js.py``).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PAGE_JS = ROOT / "app" / "static" / "js" / "config-page.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_config_page_js(node: str, script: dict[str, object], tmp_path) -> dict:
    """Executa ``script`` num DOM simulado com config-page.js carregado."""
    harness = f"""
class FakeNode {{
    constructor(tag) {{
        this.tagName = tag;
        this.attrs = {{}};
        this.listeners = {{}};
        this.textContent = "";
        this.hidden = false;
        this.style = {{}};
    }}
    setAttribute(name, value) {{
        this.attrs[name] = String(value);
    }}
    getAttribute(name) {{
        return name in this.attrs ? this.attrs[name] : null;
    }}
    removeAttribute(name) {{
        delete this.attrs[name];
    }}
    addEventListener(ev, fn) {{
        this.listeners[ev] = fn;
    }}
}}

const nodes = {{}};
globalThis.__nodes = nodes;
globalThis.__fetchCalls = [];
globalThis.__fetchMode = "ok";
globalThis.__fetchData = {{}};

globalThis.fetch = (url, options) => {{
    __fetchCalls.push({{url, method: options.method, headers: options.headers}});
    if (__fetchMode === "reject") {{
        return Promise.reject(new Error("rede indisponível"));
    }}
    return Promise.resolve({{ json: () => Promise.resolve(__fetchData) }});
}};

// Stub do motor t() do i18n.js (traduções PT do locale base).
globalThis.t = (key) => {{
    const dict = {{
        generic_error_unknown: "Erro desconhecido",
        generic_error_comm: "falha de comunicação com o servidor",
        config_test_no_key: "Nenhuma chave de API configurada para testar.",
    }};
    return dict[key] !== undefined ? dict[key] : key;
}};

global.document = {{
    getElementById: (id) => nodes[id] || null,
    querySelector: (sel) => (sel === 'meta[name="csrf-token"]' ? nodes["csrf-meta"] || null : null),
}};
globalThis.__flush = () => new Promise((resolve) => setTimeout(resolve, 0));

// O DOM tem de existir antes do require: o script lê o botão no
// carregamento (IIFE com early return) e regista o listener de imediato.
{script.get("extra_setup", "")}
require({json.dumps(str(CONFIG_PAGE_JS))});
(async () => {{
    const result = await {script.get("evaluate")};
    console.log(JSON.stringify(result));
}})().catch((err) => {{
    console.error(err && err.stack ? err.stack : err);
    process.exit(1);
}});
"""
    js_file = tmp_path / "config_page_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"config-page.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _setup(with_result=True, with_csrf=True):
    """Cria o botão de teste, o contentor de resultados e o <meta> CSRF."""
    lines = [
        """
__nodes["btn-test-astrometry"] = (() => {
    const n = new FakeNode("BUTTON");
    n.attrs["data-test-url"] = "/config/test-astrometry";
    return n;
})();"""
    ]
    if with_result:
        lines.append('__nodes["astrometry-test-result"] = new FakeNode("DIV");')
    if with_csrf:
        lines.append(
            '__nodes["csrf-meta"] = (() => { const n = new FakeNode("META");'
            ' n.attrs["content"] = "token-csrf-123"; return n; })();'
        )
    return "\n".join(lines)


def test_botao_ausente_nao_regista_listener(node, tmp_path):
    """Sem o botão no DOM o IIFE sai cedo: sem erro nem fetch."""
    result = _run_config_page_js(
        node,
        {
            "evaluate": """(async () => {
                return {fetchCalls: __fetchCalls.length};
            })()"""
        },
        tmp_path,
    )
    assert result["fetchCalls"] == 0


def test_sucesso_mostra_marcador_verde_e_mensagem(node, tmp_path):
    """Resposta de sucesso mostra ✔ com a mensagem e cor de sucesso."""
    result = _run_config_page_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {success: true, message: "Ligação efetiva"};
                __nodes["btn-test-astrometry"].listeners.click();
                await __flush();
                const div = __nodes["astrometry-test-result"];
                return {
                    hidden: div.hidden,
                    color: div.style.color,
                    text: div.textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "hidden": False,
        "color": "var(--pico-ins-color, #2e7d32)",
        "text": "✔ Ligação efetiva",
    }


def test_sucesso_sem_mensagem_mostra_apenas_marcador(node, tmp_path):
    """Sem message o conteúdo fica reduzido ao marcador ✔."""
    result = _run_config_page_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {success: true};
                __nodes["btn-test-astrometry"].listeners.click();
                await __flush();
                return {text: __nodes["astrometry-test-result"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["text"] == "✔ "


def test_erro_com_chave_e_traduzido(node, tmp_path):
    """Falha com error_key mostra a tradução com marcador ✖ e cor de erro."""
    result = _run_config_page_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    success: false,
                    message: "Nenhuma chave de API configurada para testar.",
                    error_key: "config_test_no_key",
                };
                __nodes["btn-test-astrometry"].listeners.click();
                await __flush();
                const div = __nodes["astrometry-test-result"];
                return {hidden: div.hidden, color: div.style.color, text: div.textContent};
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "hidden": False,
        "color": "var(--pico-del-color, #c62828)",
        "text": "✖ Nenhuma chave de API configurada para testar.",
    }


def test_erro_sem_chave_usa_mensagem_pt(node, tmp_path):
    """Sem error_key fica a mensagem PT devolvida pelo servidor."""
    result = _run_config_page_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {success: false, message: "Resposta inesperada (200)."};
                __nodes["btn-test-astrometry"].listeners.click();
                await __flush();
                return {text: __nodes["astrometry-test-result"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["text"] == "✖ Resposta inesperada (200)."


def test_erro_sem_detalhe_usa_chave_generico(node, tmp_path):
    """Sem message nem error_key usa a tradução de generic_error_unknown."""
    result = _run_config_page_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {success: false};
                __nodes["btn-test-astrometry"].listeners.click();
                await __flush();
                return {text: __nodes["astrometry-test-result"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["text"] == "✖ Erro desconhecido"


def test_falha_de_rede_mostra_erro_generico(node, tmp_path):
    """Fetch rejeitado (rede abaixo) activa o catch com feedback traduzível."""
    result = _run_config_page_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchMode = "reject";
                __nodes["btn-test-astrometry"].listeners.click();
                await __flush();
                return {text: __nodes["astrometry-test-result"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["text"] == "✖ falha de comunicação com o servidor"


def test_aria_busy_e_csrf_no_pedido(node, tmp_path):
    """O POST leva aria-busy durante o pedido, o token CSRF e limpa no fim."""
    result = _run_config_page_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {success: true, message: "ok"};
                const btn = __nodes["btn-test-astrometry"];
                btn.listeners.click();
                const busyDuring = btn.attrs["aria-busy"];
                await __flush();
                return {
                    busyDuring,
                    busyAfter: btn.attrs["aria-busy"] ?? null,
                    url: __fetchCalls[0].url,
                    method: __fetchCalls[0].method,
                    csrf: __fetchCalls[0].headers["X-CSRFToken"],
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "busyDuring": "true",
        "busyAfter": None,
        "url": "/config/test-astrometry",
        "method": "POST",
        "csrf": "token-csrf-123",
    }


def test_sem_contentor_de_resultado_nao_falha(node, tmp_path):
    """Sem #astrometry-test-result o showResult sai cedo sem lançar erro."""
    result = _run_config_page_js(
        node,
        {
            "extra_setup": _setup(with_result=False),
            "evaluate": """(async () => {
                __fetchData = {success: true, message: "ok"};
                __nodes["btn-test-astrometry"].listeners.click();
                await __flush();
                return {status: "ok"};
            })()""",
        },
        tmp_path,
    )
    assert result == {"status": "ok"}


def test_resultado_oculto_no_arranque_do_pedido(node, tmp_path):
    """Cada novo pedido oculta o resultado anterior até chegar a resposta."""
    result = _run_config_page_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                const div = __nodes["astrometry-test-result"];
                div.hidden = false;
                div.textContent = "✔ resultado antigo";
                __fetchData = {success: true, message: "ok"};
                __nodes["btn-test-astrometry"].listeners.click();
                const hiddenDuring = div.hidden;
                await __flush();
                return {hiddenDuring, hiddenAfter: div.hidden};
            })()""",
        },
        tmp_path,
    )
    assert result == {"hiddenDuring": True, "hiddenAfter": False}
