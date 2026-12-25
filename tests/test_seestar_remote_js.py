# SPDX-License-Identifier: GPL-2.0-only
"""Testes do controlo remoto do Seestar ``app/static/js/seestar_remote.js``.

O ``seestar_remote.js`` liga o cartão de controlo remoto da página de backup
(visitantes só admin): verifica o estado via GET ``/backup/seestar/status`` e
executa acções via POST ``/backup/seestar/action`` com token CSRF do
``<meta>``, traduzindo os erros pela chave ``error_key`` do servidor (com
reserva literal PT). Estes testes executam o script num DOM e ``fetch``
simulados via Node (mesmo padrão de ``tests/test_calc_buttons_js.py``).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SEESTAR_JS = ROOT / "app" / "static" / "js" / "seestar_remote.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_seestar_js(node: str, script: dict[str, object], tmp_path) -> dict:
    """Executa ``script`` num DOM simulado com seestar_remote.js carregado.

    O harness é gravado num ficheiro ``.js`` temporário (e não passado por
    ``-e``) porque o conteúdo inclui aspas, newlines e acentos; devolve o
    stdout como JSON (o harness imprime o resultado).
    """
    harness = f"""
class FakeNode {{
    constructor(tag) {{
        this.tagName = tag;
        this.attrs = {{}};
        this.listeners = {{}};
        this.textContent = "";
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
}}

const nodes = {{}};
const actionButtons = [];
globalThis.__nodes = nodes;
globalThis.__actionButtons = actionButtons;
globalThis.__fetchCalls = [];
globalThis.__fetchMode = "ok";
globalThis.__fetchData = {{}};

globalThis.fetch = (url, options) => {{
    __fetchCalls.push({{
        url,
        method: (options && options.method) || "GET",
        headers: options ? options.headers : null,
        body: options ? options.body : null,
    }});
    if (__fetchMode === "reject") {{
        return Promise.reject(new Error("rede indisponível"));
    }}
    return Promise.resolve({{ json: () => Promise.resolve(__fetchData) }});
}};

// Stub do motor t() do i18n.js: traduz as chaves usadas pelo módulo,
// marcando a tradução para o teste poder distingui-la dos literais PT.
// Suporta interpolação {{nome}} como o motor real (split/join por chave).
globalThis.t = (key, vars) => {{
    const dict = {{
        seestar_remote_connected: "Ligado (traduzido)",
        seestar_remote_disconnected: "Desligado ou inacessível (traduzido)",
        seestar_remote_ok: "Acção concluída. (traduzido)",
        seestar_remote_failed: "A acção falhou. (traduzido)",
        seestar_comm_error: "Erro ao comunicar com o Seestar. (traduzido)",
        seestar_unavailable: "O telescópio está inacessível. (traduzido)",
        seestar_host_not_configured: "Endereço não configurado. (traduzido)",
        seestar_invalid_exposure: "Tempo de exposição inválido. (traduzido)",
        seestar_remote_slewing: "Em movimento (traduzido)",
        seestar_remote_tracking_on: "A rastrear (traduzido)",
        seestar_remote_tracking_off: "Sem rastreamento (traduzido)",
        seestar_remote_coords: "AR {{ra}} h · Dec {{dec}}° (traduzido)",
    }};
    let value = dict[key] !== undefined ? dict[key] : key;
    if (vars && typeof vars === "object") {{
        for (const name in vars) {{
            value = value.split("{{" + name + "}}").join(String(vars[name]));
        }}
    }}
    return value;
}};

global.document = {{
    getElementById: (id) => nodes[id] || null,
    querySelector: (sel) =>
        sel === 'meta[name="csrf-token"]' ? nodes["csrf-meta"] || null : null,
    querySelectorAll: (sel) => (sel === "[data-seestar-action]" ? actionButtons : []),
}};
globalThis.__flush = () => new Promise((resolve) => setTimeout(resolve, 0));
globalThis.__makeActionButton = (action) => {{
    const btn = new FakeNode("BUTTON");
    btn.attrs["data-seestar-action"] = action;
    btn.attrs["data-action-url"] = "/backup/seestar/action";
    actionButtons.push(btn);
    return btn;
}};
globalThis.__makeInput = (id, value) => {{
    const input = new FakeNode("INPUT");
    input.value = String(value);
    nodes[id] = input;
    return input;
}};

// O DOM tem de existir antes do require: o IIFE lê os elementos no
// carregamento (early return sem eles) e regista os listeners de imediato.
{script.get("extra_setup", "")}
require({json.dumps(str(SEESTAR_JS))});
(async () => {{
    const result = await {script.get("evaluate")};
    console.log(JSON.stringify(result));
}})().catch((err) => {{
    console.error(err && err.stack ? err.stack : err);
    process.exit(1);
}});
"""
    js_file = tmp_path / "seestar_remote_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"seestar_remote.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


# Setup completo do cartão de controlo remoto (elementos + meta CSRF).
_FULL_SETUP = """
__nodes["seestar-remote-status"] = new FakeNode("SPAN");
__nodes["seestar-remote-details"] = new FakeNode("SMALL");
__nodes["seestar-remote-result"] = new FakeNode("SPAN");
__nodes["seestar-remote-check"] = (() => {
    const n = new FakeNode("BUTTON");
    n.attrs["data-status-url"] = "/backup/seestar/status";
    return n;
})();
__nodes["csrf-meta"] = (() => { const n = new FakeNode("META");
    n.attrs["content"] = "token-csrf-123"; return n; })();
"""


def test_elementos_ausentes_nao_registam_nada(node, tmp_path):
    """Sem o cartão no DOM (utilizador não admin) o IIFE sai cedo: sem fetch."""
    result = _run_seestar_js(
        node,
        {
            "evaluate": """(async () => {
                await __flush();
                return {fetchCalls: __fetchCalls.length};
            })()""",
        },
        tmp_path,
    )
    assert result == {"fetchCalls": 0}


def test_verificar_estado_ligado(node, tmp_path):
    """Estado connected=True mostra a tradução de seestar_remote_connected."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP,
            "evaluate": """(async () => {
                __fetchData = {connected: true, status: {state: "connected"}};
                __nodes["seestar-remote-check"].listeners.click();
                await __flush();
                return {
                    status: __nodes["seestar-remote-status"].textContent,
                    busy: "aria-busy" in __nodes["seestar-remote-check"].attrs,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"status": "Ligado (traduzido)", "busy": False}


def test_verificar_estado_error_key_traduzido(node, tmp_path):
    """503 com error_key mostra a tradução da chave do servidor."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP,
            "evaluate": """(async () => {
                __fetchData = {connected: false, status: null,
                               error_key: "seestar_unavailable"};
                __nodes["seestar-remote-check"].listeners.click();
                await __flush();
                return {status: __nodes["seestar-remote-status"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result == {"status": "O telescópio está inacessível. (traduzido)"}


def test_verificar_estado_falha_de_rede(node, tmp_path):
    """Fetch rejeitado (rede caída) mostra seestar_remote_disconnected."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP,
            "evaluate": """(async () => {
                __fetchMode = "reject";
                __nodes["seestar-remote-check"].listeners.click();
                await __flush();
                return {
                    status: __nodes["seestar-remote-status"].textContent,
                    busy: "aria-busy" in __nodes["seestar-remote-check"].attrs,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "status": "Desligado ou inacessível (traduzido)",
        "busy": False,
    }


def test_acao_park_envia_csrf_e_payload(node, tmp_path):
    """Park faz POST JSON com token CSRF e mostra o sucesso traduzido."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP + '\n__makeActionButton("park");',
            "evaluate": """(async () => {
                __fetchData = {ok: true};
                const btn = __actionButtons[0];
                btn.listeners.click();
                await __flush();
                const call = __fetchCalls[0];
                return {
                    url: call.url,
                    method: call.method,
                    csrf: call.headers["X-CSRFToken"],
                    contentType: call.headers["Content-Type"],
                    body: JSON.parse(call.body),
                    result: __nodes["seestar-remote-result"].textContent,
                    busy: "aria-busy" in btn.attrs,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "url": "/backup/seestar/action",
        "method": "POST",
        "csrf": "token-csrf-123",
        "contentType": "application/json",
        "body": {"action": "park"},
        "result": "Acção concluída. (traduzido)",
        "busy": False,
    }


def test_acao_capture_inclui_exposicao(node, tmp_path):
    """Capture envia o tempo de exposição lido do input."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP
            + '\n__makeActionButton("capture");\n__makeInput("seestar-exposure", 45);',
            "evaluate": """(async () => {
                __fetchData = {ok: true};
                __actionButtons[0].listeners.click();
                await __flush();
                return {body: JSON.parse(__fetchCalls[0].body)};
            })()""",
        },
        tmp_path,
    )
    assert result == {"body": {"action": "capture", "exposure": 45}}


def test_acao_slew_inclui_coordenadas(node, tmp_path):
    """Slew envia AR e Dec lidos dos inputs."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP
            + '\n__makeActionButton("slew");\n'
            + '__makeInput("seestar-ra", 12.5);\n__makeInput("seestar-dec", -30);',
            "evaluate": """(async () => {
                __fetchData = {ok: true};
                __actionButtons[0].listeners.click();
                await __flush();
                return {body: JSON.parse(__fetchCalls[0].body)};
            })()""",
        },
        tmp_path,
    )
    assert result == {"body": {"action": "slew", "ra": 12.5, "dec": -30}}


def test_acao_falha_error_key_traduzido(node, tmp_path):
    """Acção rejeitada com error_key mostra a tradução da chave do servidor."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP
            + '\n__makeActionButton("capture");\n'
            + '__makeInput("seestar-exposure", 0);',
            "evaluate": """(async () => {
                __fetchData = {ok: false, error: "Tempo de exposição inválido.",
                               error_key: "seestar_invalid_exposure"};
                __actionButtons[0].listeners.click();
                await __flush();
                return {result: __nodes["seestar-remote-result"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result == {"result": "Tempo de exposição inválido. (traduzido)"}


def test_acao_falha_sem_chave_usa_reserva(node, tmp_path):
    """Acção rejeitada sem error_key nem error usa a reserva traduzida."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP + '\n__makeActionButton("abort");',
            "evaluate": """(async () => {
                __fetchData = {ok: false};
                __actionButtons[0].listeners.click();
                await __flush();
                return {result: __nodes["seestar-remote-result"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result == {"result": "A acção falhou. (traduzido)"}


def test_acao_falha_de_rede_usa_chave_de_comunicacao(node, tmp_path):
    """Fetch rejeitado na acção mostra seestar_comm_error."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP + '\n__makeActionButton("abort");',
            "evaluate": """(async () => {
                __fetchMode = "reject";
                __actionButtons[0].listeners.click();
                await __flush();
                return {result: __nodes["seestar-remote-result"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result == {"result": "Erro ao comunicar com o Seestar. (traduzido)"}


def test_verificar_estado_detalhes_rastreamento_e_coords(node, tmp_path):
    """Ligado mostra rastreamento e coordenadas atuais na linha de detalhes."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP,
            "evaluate": """(async () => {
                __fetchData = {connected: true, status: {connected: true,
                               slewing: false, tracking: true, ra: 12.5, dec: -30}};
                __nodes["seestar-remote-check"].listeners.click();
                await __flush();
                return {
                    status: __nodes["seestar-remote-status"].textContent,
                    details: __nodes["seestar-remote-details"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "status": "Ligado (traduzido)",
        "details": "A rastrear (traduzido) · AR 12.50 h · Dec -30.00° (traduzido)",
    }


def test_verificar_estado_detalhes_slewing(node, tmp_path):
    """Telescópio em movimento mostra a chave de slewing antes do rastreamento."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP,
            "evaluate": """(async () => {
                __fetchData = {connected: true, status: {slewing: true,
                               tracking: false, ra: 1, dec: 2}};
                __nodes["seestar-remote-check"].listeners.click();
                await __flush();
                return {details: __nodes["seestar-remote-details"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "details": "Em movimento (traduzido) · Sem rastreamento (traduzido)"
        " · AR 1.00 h · Dec 2.00° (traduzido)",
    }


def test_verificar_estado_detalhes_limpos_quando_desligado(node, tmp_path):
    """Depois de ligado, uma resposta desligada limpa a linha de detalhes."""
    result = _run_seestar_js(
        node,
        {
            "extra_setup": _FULL_SETUP,
            "evaluate": """(async () => {
                __fetchData = {connected: true, status: {tracking: true, ra: 5, dec: 5}};
                __nodes["seestar-remote-check"].listeners.click();
                await __flush();
                __fetchData = {connected: false, error_key: "seestar_unavailable"};
                __nodes["seestar-remote-check"].listeners.click();
                await __flush();
                return {
                    status: __nodes["seestar-remote-status"].textContent,
                    details: __nodes["seestar-remote-details"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "status": "O telescópio está inacessível. (traduzido)",
        "details": "",
    }
