# SPDX-License-Identifier: GPL-2.0-only
"""Testes do proxy Telescopius ``app/static/js/telescopius.js``.

O ``telescopius.js`` (R1-2) encaminha pedidos via ``/telescopius/proxy`` com
apresentação segura do conteúdo: DOM criado programaticamente (sem
``innerHTML``), renderização consoante o tipo de conteúdo (imagem/JSON/HTML),
extração de pathname de URLs completas e estado ``aria-busy`` no botão.
Estes testes executam o script num DOM e ``fetch``/``DOMParser`` simulados
via Node (mesmo padrão de ``tests/test_weather_js.py``).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TELESCOPIUS_JS = ROOT / "app" / "static" / "js" / "telescopius.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_telescopius_js(node: str, script: dict[str, object], tmp_path) -> dict:
    """Executa ``script`` num DOM simulado com telescopius.js carregado."""
    harness = f"""
class FakeNode {{
    constructor(tag) {{
        this.tagName = tag;
        this.attrs = {{}};
        this.listeners = {{}};
        this.children = [];
        this.textContent = "";
        this.hidden = false;
        this.style = {{}};
        this.value = "";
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
    appendChild(child) {{
        this.children.push(child);
        return child;
    }}
    removeChild(child) {{
        this.children = this.children.filter((c) => c !== child);
        return child;
    }}
    get firstChild() {{
        return this.children.length > 0 ? this.children[0] : null;
    }}
    querySelector(sel) {{
        return sel === "button[type=submit]" ? this.submitBtn || null : null;
    }}
}}

const nodes = {{}};
globalThis.__nodes = nodes;
globalThis.__fetchCalls = [];
globalThis.__fetchMode = "ok";
globalThis.__fetchOk = true;
globalThis.__fetchStatus = 200;
globalThis.__contentType = "text/html";
globalThis.__fetchText = "";
globalThis.__domParserResult = null;
globalThis.window = globalThis;

globalThis.fetch = (url, options) => {{
    __fetchCalls.push({{url, options}});
    if (__fetchMode === "reject") {{
        return Promise.reject(new Error("rede indisponível"));
    }}
    if (__fetchMode === "defer") {{
        return new Promise((resolve) => {{
            globalThis.__resolveFetch = resolve;
        }});
    }}
    return Promise.resolve({{
        ok: __fetchOk,
        status: __fetchStatus,
        headers: {{
            get: (name) => (name === "content-type" ? __contentType : null),
        }},
        text: () => Promise.resolve(__fetchText),
    }});
}};

// Stub do DOMParser: o resultado é injetável por teste (__domParserResult).
globalThis.DOMParser = class FakeDOMParser {{
    parseFromString(text) {{
        return globalThis.__domParserResult || {{title: "", body: {{innerText: text}}}};
    }}
}};

// Stub do motor t() do i18n.js (traduções PT do locale base); os testes
// podem removê-lo (delete window.t) para exercitar os fallbacks.
globalThis.t = (key) => {{
    const dict = {{
        telescopius_loading: "A carregar…",
        telescopius_loaded: "Conteúdo carregado.",
        telescopius_error: "Erro ao contactar o Telescopius. Tente novamente.",
        telescopius_empty: "(sem conteúdo legível)",
        telescopius_invalid_url: "URL inválida.",
        telescopius_image_alt: "Imagem do Telescopius",
    }};
    return dict[key] !== undefined ? dict[key] : key;
}};

globalThis.document = {{
    getElementById: (id) => nodes[id] || null,
    createElement: (tag) => new FakeNode(tag.toUpperCase()),
}};
globalThis.__flush = () => new Promise((resolve) => setTimeout(resolve, 0));
globalThis.__serialize = (node) => {{
    if (node.children.length === 0) {{
        return {{
            tag: node.tagName,
            text: node.textContent,
            attrs: node.attrs,
            src: node.src,
            alt: node.alt,
            style: node.style,
        }};
    }}
    return {{tag: node.tagName, children: node.children.map(__serialize)}};
}};

// O DOM tem de existir antes do require: o script lê o formulário no
// carregamento (IIFE com early return) e regista o listener de imediato.
{script.get("extra_setup", "")}
require({json.dumps(str(TELESCOPIUS_JS))});
(async () => {{
    const result = await {script.get("evaluate")};
    console.log(JSON.stringify(result));
}})().catch((err) => {{
    console.error(err && err.stack ? err.stack : err);
    process.exit(1);
}});
"""
    js_file = tmp_path / "telescopius_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"telescopius.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _setup(with_form=True, with_button=True):
    """Cria formulário, campo de caminho, estado, resultados e botão opcionais."""
    lines = []
    if with_form:
        lines.append(
            """
__nodes["telescopius-form"] = (() => {
    const n = new FakeNode("FORM");
    n.submitBtn = new FakeNode("BUTTON");
    return n;
})();
__nodes["telescopius-path"] = Object.assign(new FakeNode("INPUT"), {value: "/M42"});
__nodes["telescopius-status"] = new FakeNode("P");
__nodes["telescopius-result"] = new FakeNode("DIV");"""
        )
    else:
        lines.append('__nodes["telescopius-status"] = new FakeNode("P");')
    if with_form and not with_button:
        lines.append(
            """
__nodes["telescopius-form"].submitBtn = null;"""
        )
    return "\n".join(lines)


def test_sem_formulario_nao_regista_listener(node, tmp_path):
    """Sem #telescopius-form no DOM o IIFE sai cedo: sem listeners nem fetch."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(with_form=False),
            "evaluate": """(async () => {
                return {fetchCalls: __fetchCalls.length};
            })()""",
        },
        tmp_path,
    )
    assert result["fetchCalls"] == 0


def test_submit_vazio_ignora_pedido(node, tmp_path):
    """Campo vazio (ou só espaços) aborta o submit sem fetch nem estado."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __nodes["telescopius-path"].value = "   ";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {
                    fetchCalls: __fetchCalls.length,
                    status: __nodes["telescopius-status"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"fetchCalls": 0, "status": ""}


def test_url_invalida_mostra_status_de_erro(node, tmp_path):
    """URL http:// malformada (new URL lança) mostra a mensagem de erro."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __nodes["telescopius-path"].value = "http://";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {
                    fetchCalls: __fetchCalls.length,
                    status: __nodes["telescopius-status"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"fetchCalls": 0, "status": "URL inválida."}


def test_caminho_simples_e_enviado_ao_proxy(node, tmp_path):
    """Caminho '/alvo' é encaminho direktmente; sem '/' inicial é prefixado."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __contentType = "text/html";
                __fetchText = "ok";
                __nodes["telescopius-path"].value = "/M42";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const first = __fetchCalls[0].url;
                __nodes["telescopius-path"].value = "M42";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {first, second: __fetchCalls[1].url};
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "first": "/telescopius/proxy?path=%2FM42",
        "second": "/telescopius/proxy?path=%2FM42",
    }


def test_url_completa_extrai_pathname(node, tmp_path):
    """URL completa https://…/alvo?x=1 é reduzida ao pathname '/alvo'."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __contentType = "text/html";
                __fetchText = "ok";
                __nodes["telescopius-path"].value =
                    "https://www.telescopius.com/alvo?x=1#frag";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {url: __fetchCalls[0].url, options: __fetchCalls[0].options};
            })()""",
        },
        tmp_path,
    )
    assert result["url"] == "/telescopius/proxy?path=%2Falvo"
    assert result["options"] == {"credentials": "same-origin", "headers": {"Accept": "*/*"}}


def test_imagem_renderizada_com_alt_traduzido(node, tmp_path):
    """content-type image/* cria <img> com src do proxy e alt traduzido."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __contentType = "image/jpeg";
                __nodes["telescopius-path"].value = "/M42";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const result = __nodes["telescopius-result"];
                return {
                    hidden: result.hidden,
                    img: __serialize(result.children[0]),
                    status: __nodes["telescopius-status"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["hidden"] is False
    assert result["img"]["tag"] == "IMG"
    assert result["img"]["src"] == "/telescopius/proxy?path=%2FM42"
    assert result["img"]["alt"] == "Imagem do Telescopius"
    assert result["img"]["style"]["maxWidth"] == "100%"
    assert result["status"] == ""


def test_json_formatado_e_apresentado(node, tmp_path):
    """content-type application/json é formatado com indentação de 2."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __contentType = "application/json";
                __fetchText = '{"a":1,"b":[2,3]}';
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const result = __nodes["telescopius-result"];
                return {
                    tag: result.children[0].tagName,
                    text: result.children[0].textContent,
                    status: __nodes["telescopius-status"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["tag"] == "PRE"
    assert result["text"] == '{\n  "a": 1,\n  "b": [\n    2,\n    3\n  ]\n}'
    assert result["status"] == "Conteúdo carregado."


def test_json_invalido_mantem_texto_original(node, tmp_path):
    """JSON malformado é apresentado como está (catch interno do parse)."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __contentType = "application/json";
                __fetchText = "não sou JSON {{{";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {text: __nodes["telescopius-result"].children[0].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["text"] == "não sou JSON {{{"


def test_html_com_titulo_e_excerto_normalizado(node, tmp_path):
    """HTML com título mostra <strong> e o corpo como excerto normalizado."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __contentType = "text/html";
                __fetchText = "<html>...</html>";
                __domParserResult = {
                    title: "Telescopius — M42",
                    body: {innerText: "  texto   com\\nespaços  "},
                };
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const result = __nodes["telescopius-result"];
                return __serialize(result);
            })()""",
        },
        tmp_path,
    )
    heading = result["children"][0]
    assert heading["tag"] == "STRONG"
    assert heading["text"] == "Telescopius — M42"
    assert result["children"][1]["text"] == "texto com espaços"


def test_html_usa_textcontent_quando_sem_innertext(node, tmp_path):
    """Sem innerText o excerto usa textContent do corpo (fallback)."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __domParserResult = {title: "", body: {innerText: "", textContent: "conteúdo"}};
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const children = __nodes["telescopius-result"].children;
                return {count: children.length, text: children[0].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result == {"count": 1, "text": "conteúdo"}


def test_html_vazio_mostra_fallback_traduzido(node, tmp_path):
    """Corpo sem texto legível mostra a tradução de telescopius_empty."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __domParserResult = {title: "", body: null};
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const children = __nodes["telescopius-result"].children;
                return {count: children.length, text: children[0].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result == {"count": 1, "text": "(sem conteúdo legível)"}


def test_excerto_limitado_a_2000_caracteres(node, tmp_path):
    """Excertos longos são cortados aos 2000 caracteres."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __domParserResult = {
                    title: "",
                    body: {innerText: "x".repeat(2500)},
                };
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {len: __nodes["telescopius-result"].children[0].textContent.length};
            })()""",
        },
        tmp_path,
    )
    assert result["len"] == 2000


def test_http_erro_mostra_mensagem_de_erro(node, tmp_path):
    """Resposta !ok lança e o catch limpa resultados com mensagem de erro."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchOk = false;
                __fetchStatus = 502;
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {
                    status: __nodes["telescopius-status"].textContent,
                    children: __nodes["telescopius-result"].children.length,
                    hidden: __nodes["telescopius-result"].hidden,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "status": "Erro ao contactar o Telescopius. Tente novamente.",
        "children": 0,
        "hidden": True,
    }


def test_falha_de_rede_mostra_erro(node, tmp_path):
    """Fetch rejeitado (rede abaixo) activa o catch com a mensagem de erro."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchMode = "reject";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {status: __nodes["telescopius-status"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["status"] == "Erro ao contactar o Telescopius. Tente novamente."


def test_aria_busy_durante_e_removido_apos(node, tmp_path):
    """aria-busy=true enquanto o pedido está pendente; removido no finally."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchMode = "defer";
                const btn = __nodes["telescopius-form"].submitBtn;
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const busyDuring = btn.attrs["aria-busy"];
                __resolveFetch({
                    ok: true, status: 200,
                    headers: {get: () => "text/html"},
                    text: () => Promise.resolve("ok"),
                });
                await __flush();
                return {busyDuring, busyAfter: btn.attrs["aria-busy"] ?? null};
            })()""",
        },
        tmp_path,
    )
    assert result["busyDuring"] == "true"
    assert result["busyAfter"] is None


def test_sem_botao_submit_aria_busy_ignorado(node, tmp_path):
    """Sem botão de submit no formulário o aria-busy é ignorado sem erro."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(with_button=False),
            "evaluate": """(async () => {
                __contentType = "text/html";
                __fetchText = "ok";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {status: __nodes["telescopius-status"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["status"] == "Conteúdo carregado."


def test_t_local_usa_window_t_quando_disponivel(node, tmp_path):
    """A função t() local usa window.t quando traduz (e fallback senão)."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                // window.t traduzido → valor usado.
                window.t = () => "Carga…";
                __contentType = "text/html";
                __fetchText = "ok";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const traduzido = __nodes["telescopius-status"].textContent;
                // window.t devolve a chave (sem tradução) → fallback PT.
                window.t = () => "telescopius_loaded";
                __nodes["telescopius-path"].value = "/Outro";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const fallback = __nodes["telescopius-status"].textContent;
                // Sem window.t → fallback PT.
                delete window.t;
                __nodes["telescopius-path"].value = "/Terceiro";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const semMotor = __nodes["telescopius-status"].textContent;
                return {traduzido, fallback, semMotor};
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "traduzido": "Carga…",
        "fallback": "Conteúdo carregado.",
        "semMotor": "Conteúdo carregado.",
    }


def test_estado_limpo_entre_pedidos(node, tmp_path):
    """Cada pedido limpa o resultado anterior antes de carregar o novo."""
    result = _run_telescopius_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __domParserResult = {title: "Um", body: {innerText: "corpo um"}};
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const antes = __nodes["telescopius-result"].children.length;
                __domParserResult = {title: "Dois", body: {innerText: "corpo dois"}};
                __nodes["telescopius-path"].value = "/Outro";
                __nodes["telescopius-form"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const depois = __nodes["telescopius-result"].children;
                return {
                    antes,
                    depois: depois.length,
                    titulo: depois[0].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"antes": 2, "depois": 2, "titulo": "Dois"}
