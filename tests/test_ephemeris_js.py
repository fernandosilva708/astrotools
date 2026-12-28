# SPDX-License-Identifier: GPL-2.0-only
"""Testes da página de efemérides ``app/static/js/ephemeris.js``.

O ``ephemeris.js`` (R2-2 movido do ``<script>`` interno) pré-preenche a data
de hoje, envia o formulário de cálculo para ``data-calculate-url`` com DOM
seguro (``replaceChildren``/``createElement``), mostra a tabela de resultados
ou o alerta "sem efemérides", e trata o botão opcional de atualização dos
dados ``.bsp``. Estes testes executam o script num DOM e ``fetch`` simulados
via Node (mesmo padrão de ``tests/test_weather_js.py``).
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EPHEMERIS_JS = ROOT / "app" / "static" / "js" / "ephemeris.js"

# Stub do motor t() do i18n.js (traduções PT do locale base). Fiel ao motor
# real: segundo argumento string actua como fallback quando a chave falta
# (usado pela fase da Lua: ``t(data.moon_phase_key, data.moon_phase)``).
T_STUB = """
globalThis.t = (key, vars) => {
    const dict = {
        eph_target: "Objeto Alvo",
        obs_ra: "Ascensão Reta (RA)",
        obs_dec: "Declinação (Dec)",
        eph_elevation: "Altitude (m)",
        eph_azimuth: "Azimute (°)",
        eph_distance: "Distância",
        eph_moon_altitude: "Altitude da Lua",
        eph_moon_azimuth: "Azimute da Lua",
        eph_moon_rise: "Nascer da Lua",
        eph_moon_set: "Pôr da Lua",
        eph_moon_phase: "Fase da Lua",
        eph_moon_illumination: "Iluminação",
        eph_moon_age: "Idade Lunar",
        obs_moon_days_unit: "dias",
        moon_phase_waning_gibbous: "Gibosa Minguante",
        eph_transit_time: "Culminação (hora local)",
        eph_transit_altitude: "Altitude máxima",
        eph_airmass: "Masa de aire",
        eph_transit_airmass: "Masa de aire (culminação)",
        eph_rise: "Nascer",
        eph_set: "Pôr",
        eph_sky_state: "Estado do Céu",
        eph_sun_altitude: "Altitude do Sol",
        eph_sky_night: "Noite Astronómica",
        eph_sky_civil: "Crepúsculo Civil",
        eph_no_ephemeris: "Não há efemérides",
        eph_update_error: "Erro ao atualizar efemérides.",
        eph_invalid_date: "Formato de data inválido. Use AAAA-MM-DD.",
        eph_unsupported_object: "Objeto não suportado.",
        eph_internal_error: "Erro interno ao calcular efemérides.",
    };
    const value = dict[key] !== undefined ? dict[key] : key;
    if (typeof vars === "string") {
        return value === key ? vars : value;
    }
    return value;
};
"""


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_ephemeris_js(
    node: str, script: dict[str, object], tmp_path, env: dict[str, str] | None = None
) -> dict:
    """Executa ``script`` num DOM simulado com ephemeris.js carregado.

    ``env`` permite fixar variáveis de ambiente (ex.: ``TZ``) no processo
    Node — necessário para testes determinísticos de conversão de fuso.
    """
    harness = f"""
class FakeNode {{
    constructor(tag) {{
        this.tagName = tag;
        this.attrs = {{}};
        this.listeners = {{}};
        this.children = [];
        this.textContent = "";
        this.className = "";
        this.disabled = false;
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
    replaceChildren(...children) {{
        this.children = children;
    }}
}}

const nodes = {{}};
globalThis.__nodes = nodes;
globalThis.__fetchCalls = [];
globalThis.__alerts = [];
globalThis.__fetchMode = "ok";
globalThis.__fetchData = {{}};

globalThis.fetch = (url, options) => {{
    __fetchCalls.push({{url, method: options.method, headers: options.headers,
        body: options.body}});
    if (__fetchMode === "reject") {{
        return Promise.reject(new Error("rede indisponível"));
    }}
    if (__fetchMode === "defer") {{
        return new Promise((resolve) => {{
            globalThis.__resolveFetch = resolve;
        }});
    }}
    return Promise.resolve({{
        status: __fetchData.__status || 200,
        json: () => Promise.resolve(__fetchData),
    }});
}};

globalThis.alert = (msg) => __alerts.push(msg);

// Serialização da árvore de nós para asserções estruturais.
globalThis.__serialize = (node) => {{
    if (node.children.length === 0) {{
        return {{
            tag: node.tagName,
            text: node.textContent,
            className: node.className,
            attrs: node.attrs,
        }};
    }}
    return {{
        tag: node.tagName,
        className: node.className,
        children: node.children.map(__serialize),
    }};
}};

globalThis.document = {{
    getElementById: (id) => nodes[id] || null,
    createElement: (tag) => new FakeNode(tag.toUpperCase()),
    querySelector: (sel) => (sel === 'meta[name="csrf-token"]' ? nodes["csrf-meta"] || null : null),
}};
globalThis.__flush = () => new Promise((resolve) => setTimeout(resolve, 0));

// O DOM tem de existir antes do require: o script lê o formulário no
// carregamento (IIFE com early return) e regista os listeners de imediato.
{script.get("t_code", T_STUB)}
{script.get("extra_setup", "")}
require({json.dumps(str(EPHEMERIS_JS))});
(async () => {{
    const result = await {script.get("evaluate")};
    console.log(JSON.stringify(result));
}})().catch((err) => {{
    console.error(err && err.stack ? err.stack : err);
    process.exit(1);
}});
"""
    js_file = tmp_path / "ephemeris_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        env={**os.environ, **(env or {})},
    )
    assert proc.returncode == 0, f"ephemeris.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _setup(with_form=True, with_bsp=True, with_csrf=True):
    """Cria formulário, campos, contentor de resultados e botão .bsp opcionais."""
    lines = []
    if with_form:
        lines.append(
            """
__nodes["ephemerisForm"] = (() => {
    const n = new FakeNode("FORM");
    n.attrs["data-calculate-url"] = "/ephemeris/calculate";
    return n;
})();
__nodes["target"] = Object.assign(new FakeNode("INPUT"), {value: "M42"});
__nodes["lat"] = Object.assign(new FakeNode("INPUT"), {value: "41.1"});
__nodes["lon"] = Object.assign(new FakeNode("INPUT"), {value: "-8.6"});
__nodes["elevation"] = Object.assign(new FakeNode("INPUT"), {value: "100"});
__nodes["date"] = Object.assign(new FakeNode("INPUT"), {value: "2026-12-25"});
__nodes["time"] = Object.assign(new FakeNode("INPUT"), {value: ""});
__nodes["results"] = new FakeNode("DIV");"""
        )
    if with_bsp:
        lines.append(
            """
__nodes["btn-update-bsp"] = (() => {
    const n = new FakeNode("BUTTON");
    n.attrs["data-update-url"] = "/ephemeris/update-bsp";
    return n;
})();"""
        )
    if with_csrf:
        lines.append(
            '__nodes["csrf-meta"] = (() => { const n = new FakeNode("META");'
            ' n.attrs["content"] = "token-csrf-123"; return n; })();'
        )
    return "\n".join(lines)


def test_sem_formulario_nao_regista_listener(node, tmp_path):
    """Sem #ephemerisForm no DOM o IIFE sai cedo: sem listeners nem fetch."""
    result = _run_ephemeris_js(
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


def test_data_de_hoje_predefinida_no_campo_date(node, tmp_path):
    """O campo de data recebe a data de hoje (valueAsDate) no carregamento."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                const date = __nodes["date"];
                return {
                    hasDate: date.valueAsDate instanceof Date,
                    year: date.valueAsDate ? date.valueAsDate.getFullYear() : null,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["hasDate"] is True
    assert result["year"] >= 2026


def test_submit_envia_payload_e_csrf(node, tmp_path):
    """O submit faz POST JSON com URL, headers e corpo correctos.

    Sem hora no campo (utilizador limpa o prefill), o payload envia só a data
    e o servidor assume 00:00 UTC — comportamento anterior mantido como
    alternativa.
    """
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __nodes["time"].value = "";  // caminho "só data" (sem hora)
                __fetchData = {status: "success", target: "m42"};
                let prevented = false;
                __nodes["ephemerisForm"].listeners.submit({
                    preventDefault: () => { prevented = true; },
                });
                await __flush();
                const call = __fetchCalls[0];
                return {
                    prevented,
                    url: call.url,
                    method: call.method,
                    contentType: call.headers["Content-Type"],
                    csrf: call.headers["X-CSRFToken"],
                    body: JSON.parse(call.body),
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "prevented": True,
        "url": "/ephemeris/calculate",
        "method": "POST",
        "contentType": "application/json",
        "csrf": "token-csrf-123",
        "body": {
            "target": "M42",
            "lat": 41.1,
            "lon": -8.6,
            "elevation": 100,
            "date": "2026-12-25",
        },
    }


def test_campo_time_predefinido_com_hora_actual(node, tmp_path):
    """O campo de hora recebe a hora local (HH:MM) no carregamento."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                const time = __nodes["time"];
                return {value: time.value, ok: /^\\d{2}:\\d{2}$/.test(time.value || "")};
            })()""",
        },
        tmp_path,
    )
    assert result["ok"] is True, f"hora predefinida fora do formato HH:MM: {result['value']!r}"


def test_submit_com_hora_converte_para_utc(node, tmp_path):
    """Com hora, o payload combina data+hora no fuso local e envia UTC ISO.

    O fuso é fixado em ``JST-9`` (UTC+9, sem horário de verão) para a
    conversão ser determinística e não-identity: as 14:30 locais de 25/12
    são as 05:30 UTC do mesmo dia.
    """
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __nodes["time"].value = "14:30";
                __fetchData = {status: "success", target: "mars"};
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {body: JSON.parse(__fetchCalls[0].body)};
            })()""",
        },
        tmp_path,
        env={"TZ": "JST-9"},
    )
    assert result["body"]["date"] == "2026-12-25T05:30+00:00"


def test_submit_com_hora_invalida_recorre_a_so_data(node, tmp_path):
    """Hora não combinável (Date inválido) recorre à data sem hora.

    O guard ``isNaN`` evita enviar string inválida: mantém a data limpa e o
    servidor assume 00:00 UTC.
    """
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __nodes["time"].value = "99:99";  // hora inválida -> Date inválido
                __fetchData = {status: "success", target: "mars"};
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {body: JSON.parse(__fetchCalls[0].body)};
            })()""",
        },
        tmp_path,
    )
    # Combinação inválida: mantém a data sem hora (servidor assume 00:00 UTC).
    assert result["body"]["date"] == "2026-12-25"


def test_payload_com_campos_vacios_usa_zero(node, tmp_path):
    """lat/lon/elevation vazios ou inválidos convertem para 0 (parseFloat || 0)."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __nodes["lat"].value = "";
                __nodes["lon"].value = "abc";
                __nodes["elevation"].value = "";
                __fetchData = {status: "success", target: "x"};
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {body: JSON.parse(__fetchCalls[0].body)};
            })()""",
        },
        tmp_path,
    )
    assert result["body"]["lat"] == 0
    assert result["body"]["lon"] == 0
    assert result["body"]["elevation"] == 0


def test_sucesso_constroi_tabela_completa(node, tmp_path):
    """Resposta de sucesso constrói a tabela com os 6 rótulos traduzidos."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "m42",
                    ra: "05h35m",
                    dec: "-05°23'",
                    alt: "45.1234°",
                    az: "180.5000°",
                    distance: "1.2345 AU",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return __serialize(__nodes["results"].children[0]);
            })()""",
        },
        tmp_path,
    )
    table = result
    assert table["tag"] == "TABLE"
    assert table["className"] == "striped"
    rows = table["children"][0]["children"]
    assert len(rows) == 6
    expected_labels = [
        "Objeto Alvo",
        "Ascensão Reta (RA)",
        "Declinação (Dec)",
        "Altitude (m)",
        "Azimute (°)",
        "Distância",
    ]
    expected_values = ["M42", "05h35m", "-05°23'", "45.1234°", "180.5000°", "1.2345 AU"]
    for row, label, value in zip(rows, expected_labels, expected_values, strict=True):
        assert row["tag"] == "TR"
        label_cell, value_cell = row["children"]
        assert label_cell["children"][0]["tag"] == "STRONG"
        assert label_cell["children"][0]["text"] == label
        assert value_cell["text"] == value


def test_sucesso_sem_alvo_nem_distancia_usa_travessao(node, tmp_path):
    """Valores null na resposta: alvo aparece como '—' e a linha de distância é omitida."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {status: "success", target: null, distance: null};
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const rows = __serialize(__nodes["results"].children[0]).children[0].children;
                return {
                    targetCell: rows[0].children[1].text,
                    rowCount: rows.length,
                };
            })()""",
        },
        tmp_path,
    )
    # Sem distância física (campo null) a linha fica de fora da tabela.
    assert result == {"targetCell": "—", "rowCount": 5}


def test_sucesso_com_posicao_da_lua_adiciona_duas_linhas(node, tmp_path):
    """Quando o servidor devolve moon_alt/moon_az, a tabela ganha as linhas da Lua."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "m31",
                    ra: "00h42m",
                    dec: "41°16'",
                    alt: "60.0000°",
                    az: "120.0000°",
                    moon_alt: "35.50°",
                    moon_az: "210.25°",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return __serialize(__nodes["results"].children[0]);
            })()""",
        },
        tmp_path,
    )
    rows = result["children"][0]["children"]
    assert len(rows) == 7
    # As duas últimas linhas são a altitude e o azimute da Lua.
    moon_alt_row, moon_az_row = rows[-2], rows[-1]
    assert moon_alt_row["children"][0]["children"][0]["text"] == "Altitude da Lua"
    assert moon_alt_row["children"][1]["text"] == "35.50°"
    assert moon_az_row["children"][0]["children"][0]["text"] == "Azimute da Lua"
    assert moon_az_row["children"][1]["text"] == "210.25°"


def test_alvo_lua_mostra_fase_iluminacao_e_idade(node, tmp_path):
    """Quando o alvo é a Lua, a tabela acrescenta fase (traduzida pela chave
    i18n com fallback PT), iluminação percentual e idade lunar com a unidade
    traduzível."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "lua",
                    ra: "12h00m",
                    dec: "-02°00'",
                    alt: "44.5000°",
                    az: "119.8000°",
                    moon_phase: "Gibosa Minguante",
                    moon_phase_key: "moon_phase_waning_gibbous",
                    moon_illumination: "86%",
                    moon_age: "21.4",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const rows = __serialize(__nodes["results"].children[0]).children[0].children;
                return rows.slice(-3).map((row) => ({
                    label: row.children[0].children[0].text,
                    value: row.children[1].text,
                }));
            })()""",
        },
        tmp_path,
    )
    assert result == [
        {"label": "Fase da Lua", "value": "Gibosa Minguante"},
        {"label": "Iluminação", "value": "86%"},
        {"label": "Idade Lunar", "value": "21.4 dias"},
    ]


def test_fase_da_lua_sem_chave_usa_rotulo_pt(node, tmp_path):
    """Payload sem moon_phase_key (defensivo): o rótulo PT vem como está."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "lua",
                    alt: "44.5000°",
                    az: "119.8000°",
                    moon_phase: "Lua Cheia",
                    moon_illumination: "100%",
                    moon_age: "14.7",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const rows = __serialize(__nodes["results"].children[0]).children[0].children;
                return rows.slice(-3).map((row) => row.children[1].text);
            })()""",
        },
        tmp_path,
    )
    assert result == ["Lua Cheia", "100%", "14.7 dias"]


def test_sucesso_com_naser_por_da_lua_adiciona_duas_linhas(node, tmp_path):
    """Quando o servidor devolve moon_rise/moon_set, a tabela ganha as linhas
    do nascer/pôr da Lua (completa o quadro de contaminação do céu)."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "m31",
                    ra: "00h42m",
                    dec: "41°16'",
                    alt: "60.0000°",
                    az: "120.0000°",
                    moon_alt: "35.50°",
                    moon_az: "210.25°",
                    moon_rise: "21:30",
                    moon_set: "09:45",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return __serialize(__nodes["results"].children[0]);
            })()""",
        },
        tmp_path,
    )
    rows = result["children"][0]["children"]
    assert len(rows) == 9
    # As duas últimas linhas são o nascer e o pôr da Lua.
    moon_rise_row, moon_set_row = rows[-2], rows[-1]
    assert moon_rise_row["children"][0]["children"][0]["text"] == "Nascer da Lua"
    assert moon_rise_row["children"][1]["text"] == "21:30"
    assert moon_set_row["children"][0]["children"][0]["text"] == "Pôr da Lua"
    assert moon_set_row["children"][1]["text"] == "09:45"


def test_sucesso_com_apenas_naser_da_lua_omite_por(node, tmp_path):
    """Lua circumpolar: só moon_rise no payload — a linha do pôr fica de fora."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "m31",
                    ra: "00h42m",
                    dec: "41°16'",
                    alt: "60.0000°",
                    az: "120.0000°",
                    moon_alt: "35.50°",
                    moon_az: "210.25°",
                    moon_rise: "21:30",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const rows = __serialize(__nodes["results"].children[0]).children[0].children;
                return {
                    rowCount: rows.length,
                    lastLabel: rows[rows.length - 1].children[0].children[0].text,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"rowCount": 8, "lastLabel": "Nascer da Lua"}


def test_sucesso_com_estado_do_ceu_adiciona_duas_linhas(node, tmp_path):
    """Quando o servidor devolve sky_key/sky_alt, a tabela ganha as linhas do
    estado do céu (traduzido pela chave, com o rótulo PT como fallback) e da
    altitude do Sol — as duas últimas linhas do bloco de sucesso."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "m31",
                    ra: "00h42m",
                    dec: "41°16'",
                    alt: "60.0000°",
                    az: "120.0000°",
                    sky_alt: "-25.0°",
                    sky_label: "Noite Astronómica",
                    sky_key: "eph_sky_night",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return __serialize(__nodes["results"].children[0]);
            })()""",
        },
        tmp_path,
    )
    rows = result["children"][0]["children"]
    assert len(rows) == 7
    # As duas últimas linhas são o estado do céu e a altitude do Sol.
    sky_row, sun_row = rows[-2], rows[-1]
    assert sky_row["children"][0]["children"][0]["text"] == "Estado do Céu"
    assert sky_row["children"][1]["text"] == "Noite Astronómica"
    assert sun_row["children"][0]["children"][0]["text"] == "Altitude do Sol"
    assert sun_row["children"][1]["text"] == "-25.0°"


def test_sucesso_sem_estado_do_ceu_omite_linhas(node, tmp_path):
    """Payload sem sky_key (satélites ou falha de cálculo): as linhas do estado
    do céu ficam de fora e a tabela mantém o número base de linhas."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "iss",
                    ra: "05h00m",
                    dec: "-10°00'",
                    alt: "30.0000°",
                    az: "180.0000°",
                    distance: "420.0 km",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return __serialize(__nodes["results"].children[0]).children[0].children.length;
            })()""",
        },
        tmp_path,
    )
    assert result == 6


def test_sucesso_com_culminacao_adiciona_duas_linhas(node, tmp_path):
    """Quando o servidor devolve transit_time/transit_alt, a tabela ganha as linhas."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "m42",
                    ra: "05h35m",
                    dec: "-05°23'",
                    alt: "60.0000°",
                    az: "180.0000°",
                    transit_time: "23:14",
                    transit_alt: "71.30°",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return __serialize(__nodes["results"].children[0]);
            })()""",
        },
        tmp_path,
    )
    rows = result["children"][0]["children"]
    assert len(rows) == 7
    # As duas últimas linhas são a hora de culminação e a altitude máxima.
    transit_time_row, transit_alt_row = rows[-2], rows[-1]
    assert transit_time_row["children"][0]["children"][0]["text"] == "Culminação (hora local)"
    assert transit_time_row["children"][1]["text"] == "23:14"
    assert transit_alt_row["children"][0]["children"][0]["text"] == "Altitude máxima"
    assert transit_alt_row["children"][1]["text"] == "71.30°"


def test_sucesso_com_naser_por_adiciona_duas_linhas(node, tmp_path):
    """Quando o servidor devolve rise/set, a tabela ganha as linhas do horizonte."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "m42",
                    ra: "05h35m",
                    dec: "-05°23'",
                    alt: "12.0000°",
                    az: "95.0000°",
                    rise: "18:42",
                    set: "07:15",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return __serialize(__nodes["results"].children[0]);
            })()""",
        },
        tmp_path,
    )
    rows = result["children"][0]["children"]
    assert len(rows) == 7
    # As duas últimas linhas são o nascer e o pôr do alvo.
    rise_row, set_row = rows[-2], rows[-1]
    assert rise_row["children"][0]["children"][0]["text"] == "Nascer"
    assert rise_row["children"][1]["text"] == "18:42"
    assert set_row["children"][0]["children"][0]["text"] == "Pôr"
    assert set_row["children"][1]["text"] == "07:15"


def test_sucesso_com_masa_de_aire_adiciona_linha(node, tmp_path):
    """Quando o servidor devolve airmass, a tabela ganha a linha 'Masa de aire'."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "m42",
                    ra: "05h35m",
                    dec: "-05°23'",
                    alt: "45.0000°",
                    az: "180.0000°",
                    airmass: "1.41",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return __serialize(__nodes["results"].children[0]);
            })()""",
        },
        tmp_path,
    )
    rows = result["children"][0]["children"]
    assert len(rows) == 6
    airmass_row = rows[-1]
    assert airmass_row["children"][0]["children"][0]["text"] == "Masa de aire"
    assert airmass_row["children"][1]["text"] == "1.41"


def test_sucesso_com_masa_de_aire_na_culminacao(node, tmp_path):
    """transit_airmass acrescenta a linha 'Masa de aire (culminação)' após a culminação."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    status: "success",
                    target: "m42",
                    ra: "05h35m",
                    dec: "-05°23'",
                    alt: "60.0000°",
                    az: "180.0000°",
                    transit_time: "23:14",
                    transit_alt: "71.30°",
                    transit_airmass: "1.05",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return __serialize(__nodes["results"].children[0]);
            })()""",
        },
        tmp_path,
    )
    rows = result["children"][0]["children"]
    assert len(rows) == 8
    airmass_row = rows[-1]
    assert airmass_row["children"][0]["children"][0]["text"] == "Masa de aire (culminação)"
    assert airmass_row["children"][1]["text"] == "1.05"


def test_resposta_nao_sucesso_mostra_alerta_sem_efemerides(node, tmp_path):
    """Status != 200 ou status != success mostra o alerta 'sem efemérides'."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {__status: 503, status: "error", message: "indisponível"};
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const p = __nodes["results"].children[0];
                return {
                    tag: p.tagName,
                    className: p.className,
                    i18n: p.attrs["data-i18n"],
                    text: p.textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "tag": "P",
        "className": "alert alert-warning",
        "i18n": "eph_no_ephemeris",
        "text": "Não há efemérides",
    }


def test_erro_com_error_key_mostra_mensagem_especifica_traduzida(node, tmp_path):
    """Resposta de erro com error_key mostra a mensagem específica traduzida.

    Diferente do aviso genérico: usa a classe ``alert-danger`` e o texto
    traduzido da chave (ex.: formato de data inválido), não "sem efemérides".
    """
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {
                    __status: 400,
                    status: "error",
                    message: "Formato de data inválido. Use AAAA-MM-DD.",
                    error_key: "eph_invalid_date",
                };
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                const p = __nodes["results"].children[0];
                return {
                    tag: p.tagName,
                    className: p.className,
                    text: p.textContent,
                    hasI18n: "data-i18n" in p.attrs,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "tag": "P",
        "className": "alert alert-danger",
        "text": "Formato de data inválido. Use AAAA-MM-DD.",
        "hasI18n": False,
    }


def test_erro_com_error_key_sem_motor_t_recorre_ao_generico(node, tmp_path):
    """Sem t() definido, um erro com error_key ainda mostra o aviso genérico.

    A ramificação específica exige ``typeof t === 'function'``; sem o motor
    de i18n o cliente não consegue traduzir a chave e mantém o fallback
    estático "Sem efemérides." (evita mostrar a chave crua ao utilizador).
    """
    result = _run_ephemeris_js(
        node,
        {
            "t_code": "",
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {status: "error", error_key: "eph_unsupported_object"};
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {
                    className: __nodes["results"].children[0].className,
                    text: __nodes["results"].children[0].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"className": "alert alert-warning", "text": "Sem efemérides."}


def test_falha_de_rede_mostra_alerta_sem_efemerides(node, tmp_path):
    """Fetch rejeitado (rede abaixo) também mostra o alerta 'sem efemérides'."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchMode = "reject";
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {text: __nodes["results"].children[0].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["text"] == "Não há efemérides"


def test_sem_motor_t_usa_fallback_estatico(node, tmp_path):
    """Sem t() definido o alerta usa o fallback 'Sem efemérides.'."""
    result = _run_ephemeris_js(
        node,
        {
            "t_code": "",
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchData = {status: "error"};
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {text: __nodes["results"].children[0].textContent};
            })()""",
        },
        tmp_path,
    )
    assert result["text"] == "Sem efemérides."


def test_botao_bsp_envia_csrf_e_alerta_mensagem(node, tmp_path):
    """O botão .bsp faz POST com CSRF, alerta a mensagem e reactiva-se."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchMode = "defer";
                const btn = __nodes["btn-update-bsp"];
                btn.listeners.click();
                const disabledDuring = btn.disabled;
                __resolveFetch({json: () => Promise.resolve({
                    message: "Dados actualizados.",
                })});
                await __flush();
                return {
                    disabledDuring,
                    disabledAfter: btn.disabled,
                    url: __fetchCalls[0].url,
                    method: __fetchCalls[0].method,
                    csrf: __fetchCalls[0].headers["X-CSRFToken"],
                    alerts: __alerts,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {
        "disabledDuring": True,
        "disabledAfter": False,
        "url": "/ephemeris/update-bsp",
        "method": "POST",
        "csrf": "token-csrf-123",
        "alerts": ["Dados actualizados."],
    }


def test_botao_bsp_falha_alerta_traduzido(node, tmp_path):
    """Falha no update .bsp alerta a tradução de eph_update_error."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(),
            "evaluate": """(async () => {
                __fetchMode = "reject";
                const btn = __nodes["btn-update-bsp"];
                btn.listeners.click();
                await __flush();
                return {alerts: __alerts, disabledAfter: btn.disabled};
            })()""",
        },
        tmp_path,
    )
    assert result == {"alerts": ["Erro ao atualizar efemérides."], "disabledAfter": False}


def test_sem_botao_bsp_formulario_funciona(node, tmp_path):
    """O botão .bsp é opcional: sem ele o formulário continua funcional."""
    result = _run_ephemeris_js(
        node,
        {
            "extra_setup": _setup(with_bsp=False),
            "evaluate": """(async () => {
                __fetchData = {status: "success", target: "x"};
                __nodes["ephemerisForm"].listeners.submit({preventDefault: () => {}});
                await __flush();
                return {
                    fetchCalls: __fetchCalls.length,
                    rows: __serialize(__nodes["results"].children[0]).children[0].children.length,
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"fetchCalls": 1, "rows": 5}
