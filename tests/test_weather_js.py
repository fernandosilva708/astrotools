# SPDX-License-Identifier: GPL-2.0-only
"""Testes do cliente meteorológico ``app/static/js/weather.js``.

O ``weather.js`` (R2-2, movido do ``<script>`` interno; R2-i18n com
``error_key``/``seeing_key``/``transparency_key`` e ``.catch()`` para falhas
de rede) carrega a previsão horária via fetch e constrói a tabela de forma
segura (``createElement``/``textContent``, sem ``innerHTML``). Estes testes
executam o script num DOM e ``fetch`` simulados via Node (mesmo padrão de
``tests/test_layout_js.py``), com um stub do motor ``t()`` do i18n.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEATHER_JS = ROOT / "app" / "static" / "js" / "weather.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_weather_js(
    node: str, script: dict[str, object], tmp_path, extra_vars: dict | None = None
) -> dict:
    """Executa ``script`` num DOM simulado com weather.js carregado.

    O harness é gravado num ficheiro ``.js`` temporário (e não passado por
    ``-e``) porque o conteúdo inclui aspas, newlines e acentos; o resultado
    é devolvido como JSON. ``evaluate`` é um IIFE assíncrono (o fluxo de
    dados do weather.js é baseado em promessas). ``extra_vars`` permite
    pré-definir variáveis globais do harness (ex.: payloads de previsão).
    """
    extra_setup = ""
    if extra_vars:
        extra_setup = "\n".join(
            f"globalThis.{name} = {json.dumps(value)};" for name, value in extra_vars.items()
        )
    harness = f"""
const docListeners = {{}};

class FakeNode {{
    constructor(tag) {{
        this.tagName = tag;
        this.children = [];
        this.attrs = {{}};
        this.listeners = {{}};
        this.hidden = false;
        this.textContent = "";
        this.value = "";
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
    appendChild(child) {{
        this.children.push(child);
        return child;
    }}
    append(...children) {{
        this.children.push(...children);
    }}
    replaceChildren() {{
        this.children = [];
        this.textContent = "";
    }}
}}
class FakeText {{
    constructor(text) {{
        this.text = String(text);
    }}
}}

const nodes = {{}};
globalThis.__nodes = nodes;
globalThis.__fetchCalls = [];
globalThis.__tCalls = [];
globalThis.__fetchMode = "ok";
globalThis.__fetchData = {{}};

globalThis.fetch = (url) => {{
    __fetchCalls.push(url);
    if (__fetchMode === "reject") {{
        return Promise.reject(new Error("rede indisponível"));
    }}
    return Promise.resolve({{ json: () => Promise.resolve(__fetchData) }});
}};

// Stub do motor t() do i18n.js (mesmas traduções PT do locale base).
globalThis.t = (key, vars) => {{
    __tCalls.push({{key, vars: vars || null}});
    const dict = {{
        generic_error: "Erro",
        generic_error_comm: "falha de comunicação com o servidor",
        weather_fetch_error: "Não foi possível obter os dados meteorológicos.",
        weather_alert_clear: "Alerta: Céu limpo e seeing bom às {{time}}!",
        seeing_good: "Bom",
        transparency_good: "Boa",
        weather_sky_clear: "Céu Limpo",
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
    createElement: (tag) => new FakeNode(tag),
    createTextNode: (text) => new FakeText(text),
    addEventListener: (ev, fn) => {{
        docListeners[ev] = fn;
    }},
}};
globalThis.__fireDOM = () => {{
    if (docListeners["DOMContentLoaded"]) docListeners["DOMContentLoaded"]();
}};
globalThis.__docListenerCount = () => Object.keys(docListeners).length;
globalThis.__flush = () => new Promise((resolve) => setTimeout(resolve, 0));

// O DOM tem de existir antes do require: weather.js lê #location-select no
// carregamento (IIFE com early return) e regista os listeners de imediato.
{extra_setup}
{script.get("extra_setup", "")}
require({json.dumps(str(WEATHER_JS))});
(async () => {{
    const result = await {script.get("evaluate")};
    console.log(JSON.stringify(result));
}})().catch((err) => {{
    console.error(err && err.stack ? err.stack : err);
    process.exit(1);
}});
"""
    js_file = tmp_path / "weather_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"weather.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _setup():
    """Cria o select e os contentores exigidos pelo template weather/index.html."""
    return """
const select = (() => {
    const n = { tagName: "SELECT", children: [], attrs: {
        "data-api-url": "/weather/api_data",
    }, listeners: {}, hidden: false, textContent: "", value: "loc-1" };
    n.setAttribute = (name, value) => { n.attrs[name] = String(value); };
    n.getAttribute = (name) => (name in n.attrs ? n.attrs[name] : null);
    n.addEventListener = (ev, fn) => { n.listeners[ev] = fn; };
    return n;
})();
__nodes["location-select"] = select;
__nodes["weather-loading"] = { hidden: true, textContent: "" };
__nodes["weather-content"] = { hidden: false };
__nodes["weather-tbody"] = (() => {
    const n = { children: [], replaceChildren() { n.children = []; } };
    n.appendChild = (c) => { n.children.push(c); return c; };
    return n;
})();
__nodes["weather-source"] = { textContent: "" };
__nodes["weather-last-update"] = { textContent: "" };
__nodes["weather-alerts"] = { hidden: true };
__nodes["alert-text"] = { textContent: "" };
"""


def _forecast_setup(rows, last_update="x"):
    """Pré-regista ``__fetchData`` com a previsão dada (antes do arranque).

    Evita formatação de strings no ``evaluate`` (ruff UP031): o payload viaja
    numa instrução de setup separada, gerada com f-string.
    """
    payload = json.dumps(rows)
    return (
        'globalThis.__fetchData = {source: "Open-Meteo", '
        f"last_update_local: {json.dumps(last_update)}, forecast: {payload}}};"
    )


_FORECAST_ROW = {
    "time": "22:00",
    "clouds": 10,
    "temp": "12°C",
    "dew_point": "5°C",
    "humidity": "60%",
    "pressure": "1013 hPa",
    "wind": "8 km/h",
    "seeing": "Bom",
    "seeing_key": "seeing_good",
    "transparency": "Boa",
    "transparency_key": "transparency_good",
    "status": "Céu Limpo",
    "status_key": "weather_sky_clear",
}


def test_sem_select_o_script_nao_regista_nem_busca(node, tmp_path):
    """Sem #location-select no DOM o IIFE sai cedo: sem listeners nem fetch."""
    result = _run_weather_js(
        node,
        {
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                return {
                    fetchCalls: __fetchCalls.length,
                    docListeners: __docListenerCount(),
                };
            })()"""
        },
        tmp_path,
    )
    assert result["fetchCalls"] == 0
    assert result["docListeners"] == 0


def test_arranque_via_domcontentloaded_preenche_tabela(node, tmp_path):
    """O arranque dispara o fetch e constrói linhas seguras na tbody."""
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup() + _forecast_setup([_FORECAST_ROW], "2026-12-25 21:00:00"),
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                const tbody = __nodes["weather-tbody"];
                const cellText = (c) => {
                    if (c.children && c.children.length) {
                        return c.children
                            .map((x) => (x.text !== undefined ? x.text : ""))
                            .join("")
                            .trim();
                    }
                    return c.text !== undefined ? c.text : c.textContent;
                };
                const rows = tbody.children.map((tr) => tr.children.map(cellText));
                return {
                    fetchCalls: __fetchCalls,
                    rows,
                    loadingHidden: __nodes["weather-loading"].hidden,
                    contentHidden: __nodes["weather-content"].hidden,
                    source: __nodes["weather-source"].textContent,
                    lastUpdate: __nodes["weather-last-update"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["fetchCalls"] == ["/weather/api_data?location_id=loc-1"]
    assert result["rows"] == [
        [
            "22:00",
            "10%",
            "Céu Limpo",
            "12°C",
            "5°C",
            "60%",
            "1013 hPa",
            "8 km/h",
            "Bom",
            "Boa",
        ]
    ]
    assert result["loadingHidden"] is True
    assert result["contentHidden"] is False
    assert result["source"] == "Open-Meteo"
    assert result["lastUpdate"] == "2026-12-25 21:00:00"


def test_celula_de_nuvens_inclui_barra_de_progresso(node, tmp_path):
    """A célula de nuvens traz <progress value/max> mais o texto percentual."""
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup() + _forecast_setup([_FORECAST_ROW]),
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                const cloudsCell = __nodes["weather-tbody"].children[0].children[1];
                const progress = cloudsCell.children[0];
                const label = cloudsCell.children[1];
                return {
                    value: progress.value,
                    max: progress.max,
                    label: label.text,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"value": 10, "max": 100, "label": " 10%"}


def test_rotulos_sem_chave_i18n_regressam_para_pt(node, tmp_path):
    """Caches antigos sem seeing_key/transparency_key/status_key mantêm os rótulos PT."""
    legacy = {k: v for k, v in _FORECAST_ROW.items() if not k.endswith("_key")}
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup() + _forecast_setup([legacy]),
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                const cells = __nodes["weather-tbody"].children[0].children;
                return {
                    sky: cells[2].textContent,
                    seeing: cells[8].textContent,
                    transparency: cells[9].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"sky": "Céu Limpo", "seeing": "Bom", "transparency": "Boa"}


def test_ceu_traduzido_via_chave_i18n(node, tmp_path):
    """A célula de céu traduz a chave quando disponível (stub t() do harness)."""
    row = dict(_FORECAST_ROW, status_key="weather_sky_clear")
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup() + _forecast_setup([row]),
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                const cells = __nodes["weather-tbody"].children[0].children;
                return {
                    sky: cells[2].textContent,
                    tCalls: __tCalls.map((c) => c.key),
                };
            })()""",
        },
        tmp_path,
    )
    assert result["sky"] == "Céu Limpo"
    assert "weather_sky_clear" in result["tCalls"]


def test_ceu_sem_estado_fica_celula_vazia(node, tmp_path):
    """Cache antigo sem status/status_key: a célula de céu fica vazia (não inventa)."""
    row = {k: v for k, v in _FORECAST_ROW.items() if k not in ("status", "status_key")}
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup() + _forecast_setup([row]),
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                const cells = __nodes["weather-tbody"].children[0].children;
                return {sky: cells[2].textContent, cellCount: cells.length};
            })()""",
        },
        tmp_path,
    )
    assert result["sky"] == ""
    assert result["cellCount"] == 10


def test_erro_da_api_com_chave_e_traduzido(node, tmp_path):
    """Resposta com error+error_key mostra a tradução; content permanece oculto."""
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    error: "Não foi possível obter os dados meteorológicos.",
                    error_key: "weather_fetch_error",
                };
                __fireDOM();
                await __flush();
                return {
                    loading: __nodes["weather-loading"].textContent,
                    contentHidden: __nodes["weather-content"].hidden,
                    rows: __nodes["weather-tbody"].children.length,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "loading": "Não foi possível obter os dados meteorológicos.",
        "contentHidden": True,
        "rows": 0,
    }


def test_erro_da_api_sem_chave_usa_generico_com_detalhe(node, tmp_path):
    """Sem error_key a mensagem fica como 'Erro: <detalhe>' (fallback PT)."""
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {error: "Localização desconhecida."};
                __fireDOM();
                await __flush();
                return {loading: __nodes["weather-loading"].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["loading"] == "Erro: Localização desconhecida."


def test_falha_de_rede_mostra_erro_generico(node, tmp_path):
    """Fetch rejeitado (rede abaixo) activa o .catch com feedback traduzível."""
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchMode = "reject";
                __fireDOM();
                await __flush();
                return {
                    loadingHidden: __nodes["weather-loading"].hidden,
                    loading: __nodes["weather-loading"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "loadingHidden": False,
        "loading": "Erro: falha de comunicação com o servidor",
    }


def test_alerta_ceu_limpo_com_interpolacao_da_hora(node, tmp_path):
    """Nuvens baixas e seeing bom activam o alerta com a hora interpolada."""
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup() + _forecast_setup([_FORECAST_ROW]),
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                return {
                    alertsHidden: __nodes["weather-alerts"].hidden,
                    alertText: __nodes["alert-text"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["alertsHidden"] is False
    assert result["alertText"] == "Alerta: Céu limpo e seeing bom às 22:00!"


def test_sem_alerta_com_nuvens_altas(node, tmp_path):
    """Com nuvens >= 20 o alerta de céu limpo não é activado."""
    cloudy = dict(_FORECAST_ROW, clouds=60)
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup() + _forecast_setup([cloudy]),
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                return {alertsHidden: __nodes["weather-alerts"].hidden};
            })()""",
        },
        tmp_path,
    )
    assert result["alertsHidden"] is True


def test_alerta_usa_o_primeiro_horario_limpo(node, tmp_path):
    """Vários horários limpos: o alerta mostra o primeiro (o mais próximo)."""
    row2 = dict(_FORECAST_ROW, time="23:00")
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup() + _forecast_setup([_FORECAST_ROW, row2]),
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                return {
                    alertsHidden: __nodes["weather-alerts"].hidden,
                    alertText: __nodes["alert-text"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["alertsHidden"] is False
    # Primeiro horário limpo (22:00), não o último (23:00).
    assert result["alertText"] == "Alerta: Céu limpo e seeing bom às 22:00!"


def test_trocar_localizacao_esconde_alerta_anterior(node, tmp_path):
    """Ao mudar para uma localidade nublada o alerta anterior é escondido."""
    clear = dict(_FORECAST_ROW, clouds=10)
    cloudy = dict(_FORECAST_ROW, time="23:00", clouds=80)
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    source: "Open-Meteo",
                    last_update_local: "x",
                    forecast: __clearForecast,
                };
                __fireDOM();
                await __flush();
                const afterClear = __nodes["weather-alerts"].hidden;
                __fetchData = {
                    source: "Open-Meteo",
                    last_update_local: "x",
                    forecast: __cloudyForecast,
                };
                __nodes["location-select"].listeners.change();
                await __flush();
                return {
                    afterClear,
                    afterCloudy: __nodes["weather-alerts"].hidden,
                };
            })()""",
        },
        tmp_path,
        extra_vars={"__clearForecast": [clear], "__cloudyForecast": [cloudy]},
    )
    # Primeira localidade limpa: alerta visível; localidade nublada: escondido.
    assert result["afterClear"] is False
    assert result["afterCloudy"] is True


def test_mudar_localizacao_recarrega_com_novo_id(node, tmp_path):
    """Alterar o select dispara novo fetch com o location_id actualizado."""
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    source: "Open-Meteo",
                    last_update_local: "x",
                    forecast: [],
                };
                __fireDOM();
                await __flush();
                __nodes["location-select"].value = "loc-2";
                __nodes["location-select"].listeners.change();
                await __flush();
                return {fetchCalls: __fetchCalls};
            })()""",
        },
        tmp_path,
    )
    assert result["fetchCalls"] == [
        "/weather/api_data?location_id=loc-1",
        "/weather/api_data?location_id=loc-2",
    ]


def test_recarga_limpa_tabela_anterior(node, tmp_path):
    """Cada carga substitui as linhas anteriores (replaceChildren na tbody)."""
    result = _run_weather_js(
        node,
        {
            "extra_setup": _setup() + _forecast_setup([_FORECAST_ROW, _FORECAST_ROW]),
            "evaluate": """(async () => {
                __fireDOM();
                await __flush();
                const afterFirst = __nodes["weather-tbody"].children.length;
                __fetchData.forecast = __fetchData.forecast.slice(0, 1);
                __nodes["location-select"].listeners.change();
                await __flush();
                return {
                    afterFirst,
                    afterSecond: __nodes["weather-tbody"].children.length,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"afterFirst": 2, "afterSecond": 1}
