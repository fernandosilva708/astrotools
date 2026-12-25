# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos clientes JS das páginas da ISS e dos satélites.

Cobre ``app/static/js/iss.js`` e ``app/static/js/satellites.js`` (R2-2/R2-7),
que partilham o mesmo padrão: o endpoint é lido de ``data-calc-url`` no botão,
o pedido inclui o token CSRF do ``<meta>`` e o resultado é apresentado com
``textContent`` (DOM seguro), traduzindo ``error_key`` quando o servidor o
devolve. Os testes executam os scripts num DOM e ``fetch`` simulados via Node
(mesmo padrão de ``tests/test_weather_js.py``), com um stub do motor ``t()``.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ISS_JS = ROOT / "app" / "static" / "js" / "iss.js"
SATELLITES_JS = ROOT / "app" / "static" / "js" / "satellites.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_js(node: str, js_path: Path, setup: str, evaluate: str, tmp_path) -> dict:
    """Executa ``setup``+``evaluate`` num DOM simulado com o JS carregado.

    O harness é gravado num ficheiro ``.js`` temporário (e não passado por
    ``-e``) porque o conteúdo inclui aspas, newlines e acentos; o resultado é
    devolvido como JSON na última linha do stdout.
    """
    harness = f"""
const nodes = {{}};
globalThis.__nodes = nodes;
globalThis.__fetchCalls = [];
globalThis.__tCalls = [];
globalThis.__fetchMode = "ok";
globalThis.__fetchData = {{}};
globalThis.__gateResolve = null;

// "ok" resolve de imediato; "reject" simula falha de rede; "gate" segura a
// resposta até __releaseFetch() (para observar o estado aria-busy a meio).
globalThis.fetch = (url, opts) => {{
    __fetchCalls.push({{
        url: String(url),
        method: opts && opts.method,
        headers: (opts && opts.headers) || {{}},
        body: (opts && opts.body) || null,
    }});
    if (__fetchMode === "reject") {{
        return Promise.reject(new Error("rede indisponível"));
    }}
    const reply = () => ({{ json: () => Promise.resolve(__fetchData) }});
    if (__fetchMode === "gate") {{
        return new Promise((resolve) => {{
            __gateResolve = () => resolve(reply());
        }});
    }}
    return Promise.resolve(reply());
}};
globalThis.__releaseFetch = () => {{
    if (__gateResolve) {{
        const release = __gateResolve;
        __gateResolve = null;
        release();
    }}
}};

// Stub do motor t() do i18n.js (traduções PT do locale base para as chaves
// usadas por iss.js/satellites.js).
globalThis.t = (key) => {{
    __tCalls.push(key);
    const dict = {{
        generic_error: "Erro",
        generic_error_unknown: "Erro desconhecido",
        generic_error_comm: "falha de comunicação com o servidor",
        eph_distance: "Distância",
        eph_iss_not_found: "ISS ou objeto não encontrado.",
        eph_satellite_not_found: "Satélite ou objeto não encontrado.",
    }};
    return dict[key] !== undefined ? dict[key] : key;
}};

global.document = {{
    getElementById: (id) => nodes[id] || null,
    querySelector: (sel) => (sel === 'meta[name="csrf-token"]' ? nodes["csrf-meta"] || null : null),
}};
globalThis.__flush = () => new Promise((resolve) => setTimeout(resolve, 0));

// O DOM tem de existir antes do require: o IIFE lê os elementos no
// carregamento e regista o listener de imediato (early return se faltar).
{setup}
require({json.dumps(str(js_path))});
(async () => {{
    const result = await {evaluate};
    console.log(JSON.stringify(result));
}})().catch((err) => {{
    console.error(err && err.stack ? err.stack : err);
    process.exit(1);
}});
"""
    js_file = tmp_path / "harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"{js_path.name} falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _button_setup(button_id, calc_url, *, with_satellite=False):
    """Cria o botão, o meta CSRF, os selects e o contentor de resultados."""
    satellite_node = '__nodes["satellite"] = { value: "ISS (ZARYA)" };' if with_satellite else ""
    return f"""
const btn = {{ tagName: "BUTTON", attrs: {{ "data-calc-url": {json.dumps(calc_url)} }},
    listeners: {{}}, value: "", textContent: "" }};
btn.setAttribute = (n, v) => {{ btn.attrs[n] = String(v); }};
btn.getAttribute = (n) => (n in btn.attrs ? btn.attrs[n] : null);
btn.removeAttribute = (n) => {{ delete btn.attrs[n]; }};
btn.addEventListener = (ev, fn) => {{ btn.listeners[ev] = fn; }};
__nodes[{json.dumps(button_id)}] = btn;
__nodes["csrf-meta"] = {{ getAttribute: (n) => (n === "content" ? "token-teste" : null) }};
__nodes["target"] = {{ value: "jupiter" }};
__nodes["results"] = {{ textContent: "" }};
{satellite_node}
"""


def test_iss_sem_botao_o_iife_sai_cedo(node, tmp_path):
    """Sem #btn-calc-iss no DOM o IIFE termina sem registar nada nem buscar."""
    result = _run_js(
        node,
        ISS_JS,
        "",
        """(async () => {
            return { fetchCalls: __fetchCalls.length };
        })()""",
        tmp_path,
    )
    assert result["fetchCalls"] == 0


def test_iss_sucesso_mostra_distancia_e_envia_csrf(node, tmp_path):
    """O pedido usa data-calc-url, o token do meta e o alvo do select."""
    result = _run_js(
        node,
        ISS_JS,
        _button_setup("btn-calc-iss", "/ephemeris/calculate_iss")
        + 'globalThis.__fetchData = { status: "success", distance_au: "0.1234" };',
        """(async () => {
            const btn = __nodes["btn-calc-iss"];
            await btn.listeners.click();
            const call = __fetchCalls[0] || {};
            return {
                url: call.url,
                method: call.method,
                csrf: call.headers["X-CSRFToken"],
                contentType: call.headers["Content-Type"],
                body: call.body ? JSON.parse(call.body) : null,
                results: __nodes["results"].textContent,
                busy: "aria-busy" in btn.attrs,
            };
        })()""",
        tmp_path,
    )
    assert result["url"] == "/ephemeris/calculate_iss"
    assert result["method"] == "POST"
    assert result["csrf"] == "token-teste"
    assert result["contentType"] == "application/json"
    assert result["body"] == {"target": "jupiter"}
    assert result["results"] == "Distância: 0.1234 AU"
    # aria-busy é removido no finally, mesmo com sucesso.
    assert result["busy"] is False


def test_iss_aria_busy_ativo_durante_o_pedido(node, tmp_path):
    """aria-busy fica ativo enquanto o fetch está pendente e é removido depois."""
    result = _run_js(
        node,
        ISS_JS,
        _button_setup("btn-calc-iss", "/ephemeris/calculate_iss")
        + 'globalThis.__fetchMode = "gate";\n'
        + 'globalThis.__fetchData = { status: "success", distance_au: "1.0" };',
        """(async () => {
            const btn = __nodes["btn-calc-iss"];
            const pending = btn.listeners.click();
            const busyDuring = btn.attrs["aria-busy"];
            __releaseFetch();
            await pending;
            await __flush();
            return { busyDuring, busyAfter: "aria-busy" in btn.attrs };
        })()""",
        tmp_path,
    )
    assert result["busyDuring"] == "true"
    assert result["busyAfter"] is False


def test_iss_erro_traduz_error_key(node, tmp_path):
    """Erro do servidor com error_key é traduzido pelo motor t()."""
    result = _run_js(
        node,
        ISS_JS,
        _button_setup("btn-calc-iss", "/ephemeris/calculate_iss")
        + 'globalThis.__fetchData = { status: "error", '
        + 'message: "ISS ou objeto não encontrado.", error_key: "eph_iss_not_found" };',
        """(async () => {
            await __nodes["btn-calc-iss"].listeners.click();
            return { results: __nodes["results"].textContent };
        })()""",
        tmp_path,
    )
    assert result["results"] == "Erro: ISS ou objeto não encontrado."


def test_iss_erro_sem_error_key_usa_message(node, tmp_path):
    """Sem error_key (ex.: 503 dinâmico) usa a mensagem PT devolvida."""
    result = _run_js(
        node,
        ISS_JS,
        _button_setup("btn-calc-iss", "/ephemeris/calculate_iss")
        + 'globalThis.__fetchData = { status: "error", message: "Sem efemérides locais." };',
        """(async () => {
            await __nodes["btn-calc-iss"].listeners.click();
            return { results: __nodes["results"].textContent };
        })()""",
        tmp_path,
    )
    assert result["results"] == "Erro: Sem efemérides locais."


def test_iss_falha_de_rede_mostra_erro_de_comunicacao(node, tmp_path):
    """Fetch rejeitado (rede) mostra o erro genérico de comunicação."""
    result = _run_js(
        node,
        ISS_JS,
        _button_setup("btn-calc-iss", "/ephemeris/calculate_iss")
        + 'globalThis.__fetchMode = "reject";',
        """(async () => {
            await __nodes["btn-calc-iss"].listeners.click();
            return { results: __nodes["results"].textContent };
        })()""",
        tmp_path,
    )
    assert result["results"] == "Erro: falha de comunicação com o servidor"


def test_satellites_sem_botao_o_iife_sai_cedo(node, tmp_path):
    """Sem #btn-calc-satellite no DOM o IIFE termina sem registar nada nem buscar."""
    result = _run_js(
        node,
        SATELLITES_JS,
        "",
        """(async () => {
            return { fetchCalls: __fetchCalls.length };
        })()""",
        tmp_path,
    )
    assert result["fetchCalls"] == 0


def test_satellite_sucesso_envia_satellite_e_target(node, tmp_path):
    """O corpo do pedido inclui satellite e target; distância apresentada."""
    result = _run_js(
        node,
        SATELLITES_JS,
        _button_setup("btn-calc-satellite", "/ephemeris/calculate_satellite", with_satellite=True)
        + 'globalThis.__fetchData = { status: "success", distance_au: "0.5678" };',
        """(async () => {
            const btn = __nodes["btn-calc-satellite"];
            await btn.listeners.click();
            const call = __fetchCalls[0] || {};
            return {
                url: call.url,
                body: call.body ? JSON.parse(call.body) : null,
                results: __nodes["results"].textContent,
            };
        })()""",
        tmp_path,
    )
    assert result["url"] == "/ephemeris/calculate_satellite"
    assert result["body"] == {"satellite": "ISS (ZARYA)", "target": "jupiter"}
    assert result["results"] == "Distância: 0.5678 AU"


def test_satellite_erro_traduz_error_key(node, tmp_path):
    """Erro do servidor com error_key é traduzido pelo motor t()."""
    result = _run_js(
        node,
        SATELLITES_JS,
        _button_setup("btn-calc-satellite", "/ephemeris/calculate_satellite", with_satellite=True)
        + 'globalThis.__fetchData = { status: "error", '
        + 'message: "Satélite ou objeto não encontrado.", error_key: "eph_satellite_not_found" };',
        """(async () => {
            await __nodes["btn-calc-satellite"].listeners.click();
            return { results: __nodes["results"].textContent };
        })()""",
        tmp_path,
    )
    assert result["results"] == "Erro: Satélite ou objeto não encontrado."
