# SPDX-License-Identifier: GPL-2.0-only
"""Testes do planeador de sessão ``app/static/js/planner.js``.

O ``planner.js`` (R2-2 movido do ``<script>`` interno; R2-8 com cores de
tema) abre o modal de gráfico de altitude por objeto: busca ``/planner/chart``
e constrói o Chart.js com cores conformes ao tema activo, tratando erros do
servidor (objeto não encontrado) e o fecho acessível do modal. Estes testes
executam o script num DOM, ``fetch`` e ``Chart`` simulados via Node (mesmo
padrão de ``tests/test_weather_js.py``).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLANNER_JS = ROOT / "app" / "static" / "js" / "planner.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_planner_js(node: str, script: dict[str, object], tmp_path) -> dict:
    """Executa ``script`` num DOM simulado com planner.js carregado."""
    harness = f"""
const docListeners = {{}};

class FakeNode {{
    constructor(tag) {{
        this.tagName = tag;
        this.attrs = {{}};
        this.listeners = {{}};
        this.textContent = "";
        this.innerText = "";
        this.hidden = false;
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
    getContext() {{
        return {{fake: "2d-context"}};
    }}
    showModal() {{
        globalThis.__showModalCount++;
    }}
    close() {{
        globalThis.__closeCount++;
    }}
    querySelector(sel) {{
        return sel === "a.close" ? this.closeBtn || null : null;
    }}
}}

const nodes = {{}};
globalThis.__nodes = nodes;
globalThis.__fetchCalls = [];
globalThis.__chartConfigs = [];
globalThis.__destroyCount = 0;
globalThis.__showModalCount = 0;
globalThis.__closeCount = 0;
globalThis.__fetchMode = "ok";
globalThis.__fetchOk = true;
globalThis.__fetchData = {{}};
globalThis.__theme = null;

globalThis.fetch = (url) => {{
    __fetchCalls.push(url);
    if (__fetchMode === "reject") {{
        return Promise.reject(new Error("rede indisponível"));
    }}
    return Promise.resolve({{
        ok: __fetchOk,
        json: () => Promise.resolve(__fetchData),
    }});
}};

// Stub do Chart.js (CDN): regista cada configuração e as destruições.
globalThis.Chart = class FakeChart {{
    constructor(ctx, config) {{
        this.config = config;
        __chartConfigs.push(config);
    }}
    destroy() {{
        __destroyCount++;
    }}
}};

// Stub do motor t() do i18n.js (traduções PT do locale base).
globalThis.t = (key) => {{
    const dict = {{
        planner_altitude_chart: "Gráfico de Altitude",
        planner_chart_error: "Não foi possível carregar o gráfico",
        planner_chart_altitude: "Altitude (°)",
        planner_chart_airmass: "Masa de aire",
        planner_chart_degrees: "Graus (°)",
        eph_time: "Hora",
    }};
    return dict[key] !== undefined ? dict[key] : key;
}};

global.document = {{
    getElementById: (id) => nodes[id] || null,
    querySelectorAll: (sel) => (sel === ".btn-chart" ? nodes.__btnCharts || [] : []),
    addEventListener: (ev, fn) => {{
        docListeners[ev] = fn;
    }},
    documentElement: {{
        getAttribute: (name) => (name === "data-theme" ? __theme : null),
    }},
}};
globalThis.__fireDOM = () => {{
    if (docListeners["DOMContentLoaded"]) docListeners["DOMContentLoaded"]();
}};
globalThis.__docListenerCount = () => Object.keys(docListeners).length;
globalThis.__flush = () => new Promise((resolve) => setTimeout(resolve, 0));
globalThis.__clickChart = (btn) => {{
    btn.listeners.click.call(btn, {{preventDefault: () => {{}}}});
}};

// O DOM tem de existir antes do require: o script lê o modal no
// carregamento (IIFE com early return).
{script.get("extra_setup", "")}
require({json.dumps(str(PLANNER_JS))});
(async () => {{
    const result = await {script.get("evaluate")};
    console.log(JSON.stringify(result));
}})().catch((err) => {{
    console.error(err && err.stack ? err.stack : err);
    process.exit(1);
}});
"""
    js_file = tmp_path / "planner_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"planner.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _setup_planner(data_object="Marte"):
    """Cria modal, título, canvas e um botão .btn-chart no DOM simulado."""
    return f"""
__nodes["chartModal"] = (() => {{
    const n = new FakeNode("DIALOG");
    n.closeBtn = new FakeNode("A");
    return n;
}})();
__nodes["chartTitle"] = new FakeNode("H2");
__nodes["altitudeChart"] = new FakeNode("CANVAS");
__nodes.__btnCharts = [(() => {{
    const b = new FakeNode("BUTTON");
    b.attrs["data-object"] = {json.dumps(data_object)};
    return b;
}})()];
"""


def test_sem_modal_o_script_nao_regista_listener(node, tmp_path):
    """Sem #chartModal no DOM o IIFE sai cedo: sem listeners nem fetch."""
    result = _run_planner_js(
        node,
        {
            "evaluate": """(async () => {
                __fireDOM();
                return {
                    fetchCalls: __fetchCalls.length,
                    docListeners: __docListenerCount(),
                };
            })()"""
        },
        tmp_path,
    )
    assert result == {"fetchCalls": 0, "docListeners": 0}


def test_clique_no_botao_abre_modal_e_busca_grafico(node, tmp_path):
    """O clique define o título, abre o modal e busca o gráfico do objeto."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner("M42"),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: ["20:00", "21:00"], altitudes: [45, 60]};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                return {
                    title: __nodes["chartTitle"].innerText,
                    showModal: __showModalCount,
                    fetchCalls: __fetchCalls,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "title": "Gráfico de Altitude: M42",
        "showModal": 1,
        "fetchCalls": ["/planner/chart/M42"],
    }


def test_grafico_criado_com_labels_e_altitudes(node, tmp_path):
    """O Chart recebe labels/altitudes e rótulos traduzidos dos eixos."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner(),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: ["20:00"], altitudes: [30]};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                const config = __chartConfigs[0];
                return {
                    type: config.type,
                    labels: config.data.labels,
                    altitudes: config.data.datasets[0].data,
                    datasetLabel: config.data.datasets[0].label,
                    xTitle: config.options.scales.x.title.text,
                    yTitle: config.options.scales.y.title.text,
                    yMax: config.options.scales.y.max,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "type": "line",
        "labels": ["20:00"],
        "altitudes": [30],
        "datasetLabel": "Altitude (°)",
        "xTitle": "Hora",
        "yTitle": "Graus (°)",
        "yMax": 90,
    }


def test_tema_escuro_aplica_cores_de_alto_contraste(node, tmp_path):
    """Com data-theme=dark os textos/grelhas usam a paleta clara (R2-8)."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner(),
            "evaluate": """(async () => {
                __fireDOM();
                __theme = "dark";
                __fetchData = {labels: ["20:00"], altitudes: [30]};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                const scales = __chartConfigs[0].options.scales;
                return {
                    textColor: scales.x.ticks.color,
                    gridColor: scales.y.grid.color,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"textColor": "#e7eaf0", "gridColor": "rgba(231, 234, 240, 0.14)"}


def test_tema_claro_aplica_cores_predefinidas(node, tmp_path):
    """Sem tema escuro os textos/grelhas mantêm a paleta escura padrão."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner(),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: ["20:00"], altitudes: [30]};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                const scales = __chartConfigs[0].options.scales;
                return {
                    textColor: scales.x.ticks.color,
                    gridColor: scales.y.grid.color,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"textColor": "#373a47", "gridColor": "rgba(55, 58, 71, 0.14)"}


def test_erro_do_servidor_mostra_titulo_de_erro(node, tmp_path):
    """Resposta !ok mostra o título de erro em vez de rebentar com labels."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner("Vénus"),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchOk = false;
                __fetchData = {error: "Objeto não encontrado."};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                return {
                    title: __nodes["chartTitle"].innerText,
                    charts: __chartConfigs.length,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"title": "Não foi possível carregar o gráfico: Vénus", "charts": 0}


def test_labels_invalidos_tratados_como_erro(node, tmp_path):
    """Resposta 200 sem labels (array) segue o caminho de erro."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner(),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: "não-são-array"};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                return {
                    title: __nodes["chartTitle"].innerText,
                    charts: __chartConfigs.length,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["charts"] == 0
    assert result["title"].startswith("Não foi possível carregar o gráfico")


def test_recriacao_destrói_grafico_anterior(node, tmp_path):
    """Um segundo gráfico destrói o anterior antes de criar o novo."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner(),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: ["20:00"], altitudes: [30]};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                return {charts: __chartConfigs.length, destroyed: __destroyCount};
            })()""",
        },
        tmp_path,
    )
    assert result == {"charts": 2, "destroyed": 1}


def test_erro_destrói_grafico_existente(node, tmp_path):
    """Falha numa recarga destrói o gráfico anterior (estado limpo)."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner(),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: ["20:00"], altitudes: [30]};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                __fetchOk = false;
                __fetchData = {error: "falhou"};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                return {destroyed: __destroyCount};
            })()""",
        },
        tmp_path,
    )
    assert result["destroyed"] == 1


def test_nome_do_objeto_e_codificado_no_url(node, tmp_path):
    """Caracteres especiais do objeto são codificados no URL (encodeURIComponent)."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner("1P/Halley"),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: [], altitudes: []};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                return {fetchCalls: __fetchCalls};
            })()""",
        },
        tmp_path,
    )
    assert result["fetchCalls"] == ["/planner/chart/1P%2FHalley"]


def test_fecho_do_modal_acessivel(node, tmp_path):
    """O botão a.close previne a navegação e fecha o modal."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner(),
            "evaluate": """(async () => {
                __fireDOM();
                let prevented = false;
                const closeBtn = __nodes["chartModal"].closeBtn;
                closeBtn.listeners.click.call(closeBtn, {
                    preventDefault: () => { prevented = true; },
                });
                return {prevented, closeCount: __closeCount};
            })()""",
        },
        tmp_path,
    )
    assert result == {"prevented": True, "closeCount": 1}


def test_botao_com_pesquisa_transmite_instante_no_url(node, tmp_path):
    """Com data-start-date/data-start-hora o fetch inclui data/hora no URL."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner("M42")
            + """
__nodes.__btnCharts[0].attrs["data-start-date"] = "2026-12-24";
__nodes.__btnCharts[0].attrs["data-start-hora"] = "23:00";
""",
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: ["23:00"], altitudes: [30]};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                return {fetchCalls: __fetchCalls};
            })()""",
        },
        tmp_path,
    )
    # encodeURIComponent escapa os ":" da hora (%3A) — o servidor recebe o
    # valor decodificado, pelo que a pesquisa funciona na mesma.
    assert result["fetchCalls"] == ["/planner/chart/M42?data=2026-12-24&hora=23%3A00"]


def test_botao_sem_pesquisa_completa_nao_envia_parametros(node, tmp_path):
    """Com só um dos atributos de pesquisa o URL permanece sem parâmetros."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner("M42")
            + """
__nodes.__btnCharts[0].attrs["data-start-date"] = "2026-12-24";
""",
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: ["20:00"], altitudes: [30]};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                return {fetchCalls: __fetchCalls};
            })()""",
        },
        tmp_path,
    )
    assert result["fetchCalls"] == ["/planner/chart/M42"]


def test_serie_masa_de_aire_com_eixo_direito(node, tmp_path):
    """Com ``airmasses`` o gráfico ganha a segunda série no eixo y1 (direita)."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner(),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {
                    labels: ["20:00", "21:00"],
                    altitudes: [30, 40],
                    airmasses: [1.99, 1.55],
                };
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                const config = __chartConfigs[0];
                return {
                    datasetCount: config.data.datasets.length,
                    airmassLabel: config.data.datasets[1].label,
                    airmassData: config.data.datasets[1].data,
                    airmassAxis: config.data.datasets[1].yAxisID,
                    y1Position: config.options.scales.y1.position,
                    y1Title: config.options.scales.y1.title.text,
                    y1Grid: config.options.scales.y1.grid.drawOnChartArea,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "datasetCount": 2,
        "airmassLabel": "Masa de aire",
        "airmassData": [1.99, 1.55],
        "airmassAxis": "y1",
        "y1Position": "right",
        "y1Title": "Masa de aire",
        "y1Grid": False,
    }


def test_sem_masa_de_aire_sem_eixo_y1(node, tmp_path):
    """Sem ``airmasses`` o eixo y1 não é criado (gráfico igual ao anterior)."""
    result = _run_planner_js(
        node,
        {
            "extra_setup": _setup_planner(),
            "evaluate": """(async () => {
                __fireDOM();
                __fetchData = {labels: ["20:00"], altitudes: [30]};
                __clickChart(__nodes.__btnCharts[0]);
                await __flush();
                const config = __chartConfigs[0];
                return {
                    datasetCount: config.data.datasets.length,
                    hasY1: "y1" in config.options.scales,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"datasetCount": 1, "hasY1": False}
