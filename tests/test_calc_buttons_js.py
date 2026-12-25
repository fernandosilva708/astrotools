# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos botões de cálculo ``app/static/js/iss.js`` e ``satellites.js``.

Os dois scripts (R2-2 movido do ``<script>`` interno; R2-7 satélites) são
gémeos: leem o endpoint de ``data-calc-url`` no botão, enviam POST JSON com
o token CSRF do ``<meta>`` e traduzem a resposta via ``error_key`` (com
fallback para a mensagem PT ou a chave genérica), removendo o ``aria-busy``
no ``finally``. Estes testes executam cada script num DOM e ``fetch``
simulados via Node (mesmo padrão de ``tests/test_weather_js.py``),
parametrizados pelas diferenças (IDs e campos do payload).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS_DIR = ROOT / "app" / "static" / "js"

# (nome do script, id do botão, selects de entrada)
SCRIPTS = [
    ("iss.js", "btn-calc-iss", ["target"]),
    ("satellites.js", "btn-calc-satellite", ["satellite", "target"]),
]


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_calc_js(node: str, script_file: str, script: dict[str, object], tmp_path) -> dict:
    """Executa ``script`` num DOM simulado com o botão de cálculo carregado."""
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
globalThis.__nodes = nodes;
globalThis.__fetchCalls = [];
globalThis.__tCalls = [];
globalThis.__fetchMode = "ok";
globalThis.__fetchData = {{}};

globalThis.fetch = (url, options) => {{
    __fetchCalls.push({{
        url,
        method: options.method,
        headers: options.headers,
        body: options.body,
    }});
    if (__fetchMode === "reject") {{
        return Promise.reject(new Error("rede indisponível"));
    }}
    if (__fetchMode === "defer") {{
        return new Promise((resolve) => {{
            globalThis.__resolveFetch = resolve;
        }});
    }}
    return Promise.resolve({{ json: () => Promise.resolve(__fetchData) }});
}};

// Stub do motor t() do i18n.js (traduções PT do locale base).
globalThis.t = (key, vars) => {{
    __tCalls.push({{key, vars: vars || null}});
    const dict = {{
        generic_error: "Erro",
        generic_error_unknown: "Erro desconhecido",
        generic_error_comm: "falha de comunicação com o servidor",
        eph_distance: "Distância",
        eph_iss_not_found: "Corpo não encontrado nas efemérides.",
    }};
    let value = dict[key] !== undefined ? dict[key] : key;
    if (vars) {{
        for (const k of Object.keys(vars)) {{
            value = value.replace("{{" + k + "}}", vars[k]);
        }}
    }}
    return value;
}};

global.document = {{
    getElementById: (id) => nodes[id] || null,
    querySelector: (sel) => (sel === 'meta[name="csrf-token"]' ? nodes["csrf-meta"] || null : null),
}};
globalThis.__flush = () => new Promise((resolve) => setTimeout(resolve, 0));

// O DOM tem de existir antes do require: os scripts lêem o botão no
// carregamento (IIFE com early return) e registam o listener de imediato.
{script.get("extra_setup", "")}
require({json.dumps(str(JS_DIR / script_file))});
(async () => {{
    const result = await {script.get("evaluate")};
    console.log(JSON.stringify(result));
}})().catch((err) => {{
    console.error(err && err.stack ? err.stack : err);
    process.exit(1);
}});
"""
    js_file = tmp_path / f"{Path(script_file).stem}_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"{script_file} falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _setup_calc(btn_id, selects, with_csrf=True):
    """Cria o botão, os selects de entrada e o contentor de resultados."""
    lines = [
        f"""
__nodes[{json.dumps(btn_id)}] = (() => {{
    const n = new FakeNode("BUTTON");
    n.attrs["data-calc-url"] = "/ephemeris/calculate";
    return n;
}})();"""
    ]
    for select_id in selects:
        lines.append(
            f'__nodes[{json.dumps(select_id)}] = Object.assign(new FakeNode("SELECT"),'
            f" {{value: {json.dumps(select_id + '-valor')}}});"
        )
    if with_csrf:
        lines.append(
            '__nodes["csrf-meta"] = (() => { const n = new FakeNode("META");'
            ' n.attrs["content"] = "token-csrf-123"; return n; })();'
        )
    lines.append('__nodes["results"] = new FakeNode("DIV");')
    return "\n".join(lines)


@pytest.mark.parametrize("script_file,btn_id,selects", SCRIPTS)
def test_botao_ausente_nao_regista_listener(node, script_file, btn_id, selects, tmp_path):
    """Sem o botão no DOM o IIFE sai cedo: sem erro nem fetch."""
    result = _run_calc_js(
        node,
        script_file,
        {
            "evaluate": """(async () => {
                return {fetchCalls: __fetchCalls.length};
            })()"""
        },
        tmp_path,
    )
    assert result["fetchCalls"] == 0


@pytest.mark.parametrize("script_file,btn_id,selects", SCRIPTS)
def test_sucesso_mostra_distancia_e_limpa_aria_busy(node, script_file, btn_id, selects, tmp_path):
    """Resposta de sucesso mostra 'Distância: X AU' e remove o aria-busy."""
    result = _run_calc_js(
        node,
        script_file,
        {
            "extra_setup": _setup_calc(btn_id, selects),
            "evaluate": f"""(async () => {{
                __fetchData = {{status: "success", distance_au: 0.0521}};
                __nodes[{json.dumps(btn_id)}].listeners.click();
                await __flush();
                return {{
                    results: __nodes["results"].textContent,
                    ariaBusy: __nodes[{json.dumps(btn_id)}].attrs["aria-busy"] ?? null,
                }};
            }})()""",
        },
        tmp_path,
    )
    assert result["results"] == "Distância: 0.0521 AU"
    assert result["ariaBusy"] is None


@pytest.mark.parametrize("script_file,btn_id,selects", SCRIPTS)
def test_post_envia_csrf_e_payload(node, script_file, btn_id, selects, tmp_path):
    """O POST leva o token CSRF do <meta> e apenas os campos do payload."""
    result = _run_calc_js(
        node,
        script_file,
        {
            "extra_setup": _setup_calc(btn_id, selects),
            "evaluate": f"""(async () => {{
                __fetchData = {{status: "success", distance_au: 1}};
                __nodes[{json.dumps(btn_id)}].listeners.click();
                await __flush();
                const call = __fetchCalls[0];
                return {{
                    url: call.url,
                    method: call.method,
                    contentType: call.headers["Content-Type"],
                    csrf: call.headers["X-CSRFToken"],
                    body: JSON.parse(call.body),
                }};
            }})()""",
        },
        tmp_path,
    )
    expected_body = {select_id: f"{select_id}-valor" for select_id in selects}
    assert result == {
        "url": "/ephemeris/calculate",
        "method": "POST",
        "contentType": "application/json",
        "csrf": "token-csrf-123",
        "body": expected_body,
    }


@pytest.mark.parametrize("script_file,btn_id,selects", SCRIPTS)
def test_sem_meta_csrf_envia_cabecalho_vazio(node, script_file, btn_id, selects, tmp_path):
    """Sem <meta name=csrf-token> o cabeçalho X-CSRFToken vai vazio."""
    result = _run_calc_js(
        node,
        script_file,
        {
            "extra_setup": _setup_calc(btn_id, selects, with_csrf=False),
            "evaluate": f"""(async () => {{
                __fetchData = {{status: "success", distance_au: 1}};
                __nodes[{json.dumps(btn_id)}].listeners.click();
                await __flush();
                return {{csrf: __fetchCalls[0].headers["X-CSRFToken"]}};
            }})()""",
        },
        tmp_path,
    )
    assert result["csrf"] == ""


@pytest.mark.parametrize("script_file,btn_id,selects", SCRIPTS)
def test_erro_com_chave_e_traduzido(node, script_file, btn_id, selects, tmp_path):
    """Resposta de erro com error_key mostra a tradução."""
    result = _run_calc_js(
        node,
        script_file,
        {
            "extra_setup": _setup_calc(btn_id, selects),
            "evaluate": f"""(async () => {{
                __fetchData = {{
                    status: "error",
                    error: "Corpo não encontrado.",
                    error_key: "eph_iss_not_found",
                }};
                __nodes[{json.dumps(btn_id)}].listeners.click();
                await __flush();
                return {{results: __nodes["results"].textContent}};
            }})()""",
        },
        tmp_path,
    )
    assert result["results"] == "Erro: Corpo não encontrado nas efemérides."


@pytest.mark.parametrize("script_file,btn_id,selects", SCRIPTS)
def test_erro_sem_chave_usa_mensagem_pt(node, script_file, btn_id, selects, tmp_path):
    """Sem error_key fica a mensagem PT devolvida pelo servidor."""
    result = _run_calc_js(
        node,
        script_file,
        {
            "extra_setup": _setup_calc(btn_id, selects),
            "evaluate": f"""(async () => {{
                __fetchData = {{status: "error", message: "Alvo inválido."}};
                __nodes[{json.dumps(btn_id)}].listeners.click();
                await __flush();
                return {{results: __nodes["results"].textContent}};
            }})()""",
        },
        tmp_path,
    )
    assert result["results"] == "Erro: Alvo inválido."


@pytest.mark.parametrize("script_file,btn_id,selects", SCRIPTS)
def test_erro_sem_detalhe_usa_chave_generico(node, script_file, btn_id, selects, tmp_path):
    """Sem error_key nem message usa a tradução de generic_error_unknown."""
    result = _run_calc_js(
        node,
        script_file,
        {
            "extra_setup": _setup_calc(btn_id, selects),
            "evaluate": f"""(async () => {{
                __fetchData = {{status: "error"}};
                __nodes[{json.dumps(btn_id)}].listeners.click();
                await __flush();
                return {{results: __nodes["results"].textContent}};
            }})()""",
        },
        tmp_path,
    )
    assert result["results"] == "Erro: Erro desconhecido"


@pytest.mark.parametrize("script_file,btn_id,selects", SCRIPTS)
def test_falha_de_rede_mostra_erro_generico(node, script_file, btn_id, selects, tmp_path):
    """Fetch rejeitado (rede abaixo) activa o catch com feedback traduzível."""
    result = _run_calc_js(
        node,
        script_file,
        {
            "extra_setup": _setup_calc(btn_id, selects),
            "evaluate": f"""(async () => {{
                __fetchMode = "reject";
                __nodes[{json.dumps(btn_id)}].listeners.click();
                await __flush();
                return {{results: __nodes["results"].textContent}};
            }})()""",
        },
        tmp_path,
    )
    assert result["results"] == "Erro: falha de comunicação com o servidor"


@pytest.mark.parametrize("script_file,btn_id,selects", SCRIPTS)
def test_aria_busy_activo_durante_e_removido_apos(node, script_file, btn_id, selects, tmp_path):
    """aria-busy=true enquanto o pedido está pendente; removido no finally."""
    result = _run_calc_js(
        node,
        script_file,
        {
            "extra_setup": _setup_calc(btn_id, selects),
            "evaluate": f"""(async () => {{
                __fetchMode = "defer";
                const btn = __nodes[{json.dumps(btn_id)}];
                btn.listeners.click();
                await __flush();
                const busyDuring = btn.attrs["aria-busy"];
                __resolveFetch({{json: () => Promise.resolve({{
                    status: "success", distance_au: 1,
                }})}});
                await __flush();
                const busyAfter = btn.attrs["aria-busy"] ?? null;
                return {{busyDuring, busyAfter}};
            }})()""",
        },
        tmp_path,
    )
    assert result["busyDuring"] == "true"
    assert result["busyAfter"] is None
