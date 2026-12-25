# SPDX-License-Identifier: GPL-2.0-only
"""Testes do cliente de polling ``app/static/js/backup_status.js``.

A página de backup reflectia o estado só no carregamento: iniciar um backup
exigia recarregar para ver o progresso. ``backup_status.js`` faz polling de
``/backup/status.json`` enquanto o separador está visível e actualiza os três
cartões de tarefa (rclone, Seestar USB, Seestar WiFi) e o cartão do pipeline
(contagens, disco, última sessão) com DOM seguro (só ``textContent``).
Estes testes executam o script num DOM e ``fetch`` simulados via Node (mesmo
padrão de ``tests/test_weather_js.py``), com ``setInterval`` capturado para
disparar ciclos de polling de forma determinística.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BACKUP_JS = ROOT / "app" / "static" / "js" / "backup_status.js"

# Nós que o template backup/index.html expõe ao cliente.
_NODE_IDS = [
    "backup-sync-status",
    "backup-sync-result",
    "backup-sync-lastrun",
    "backup-sync-btn",
    "backup-usb-status",
    "backup-usb-result",
    "backup-usb-lastrun",
    "backup-usb-btn",
    "backup-wifi-status",
    "backup-wifi-result",
    "backup-wifi-lastrun",
    "backup-wifi-btn",
    "backup-count-pending",
    "backup-count-uploaded",
    "backup-count-purged",
    "backup-disk-free",
    "backup-last-session",
]


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_backup_js(node: str, script: dict[str, object], tmp_path) -> dict:
    """Executa ``script`` num DOM simulado com backup_status.js carregado.

    O harness é gravado num ficheiro ``.js`` temporário (o conteúdo inclui
    aspas, newlines e acentos); o resultado sai como JSON na última linha.
    ``setInterval`` é capturado (sem agendamento real) para os ciclos de
    polling serem disparados manualmente via ``__poll()``.
    """
    harness = f"""
const docListeners = {{}};

class FakeNode {{
    constructor(tag) {{
        this.tagName = tag;
        this.attrs = {{}};
        this.textContent = "";
        this.disabled = false;
    }}
    setAttribute(name, value) {{
        this.attrs[name] = String(value);
    }}
    getAttribute(name) {{
        return name in this.attrs ? this.attrs[name] : null;
    }}
}}

const nodes = {{}};
globalThis.__nodes = nodes;
globalThis.__fetchCalls = [];
globalThis.__fetchMode = "ok";
globalThis.__fetchData = {{}};
globalThis.__intervals = [];
let __pendingResolve = null;

globalThis.setInterval = (fn, ms) => {{
    __intervals.push({{fn, ms, cleared: false}});
    return __intervals.length;
}};
globalThis.clearInterval = (id) => {{
    if (id && __intervals[id - 1]) {{
        __intervals[id - 1].cleared = true;
    }}
}};

globalThis.fetch = (url) => {{
    __fetchCalls.push(url);
    if (__fetchMode === "reject") {{
        return Promise.reject(new Error("rede indisponível"));
    }}
    if (__fetchMode === "bad") {{
        return Promise.resolve({{ok: false, status: 500}});
    }}
    if (__fetchMode === "deferred") {{
        return new Promise((resolve) => {{
            __pendingResolve = resolve;
        }});
    }}
    return Promise.resolve({{ok: true, json: () => Promise.resolve(__fetchData)}});
}};
globalThis.__resolveFetch = (data) => {{
    __pendingResolve({{ok: true, json: () => Promise.resolve(data)}});
}};

// Stub do motor t() do i18n.js (traduções PT do locale base).
globalThis.t = (key) => {{
    const dict = {{
        backup_running: "A sincronizar...",
        backup_stopped: "Parado",
        backup_seestar_running: "A transferir...",
        backup_seestar_stopped: "Inativo",
        backup_never: "Nunca",
        backup_session_none: "Sem sessões registadas.",
        backup_verified_files: "ficheiros verificados",
    }};
    return dict[key] !== undefined ? dict[key] : key;
}};

global.document = {{
    readyState: "complete",
    visibilityState: "visible",
    getElementById: (id) => nodes[id] || null,
    addEventListener: (ev, fn) => {{
        docListeners[ev] = fn;
    }},
}};
globalThis.__fireVisibility = () => {{
    if (docListeners["visibilitychange"]) docListeners["visibilitychange"]();
}};
globalThis.__poll = async () => {{
    const live = __intervals.filter((entry) => entry && !entry.cleared);
    for (const entry of live) {{
        await entry.fn();
    }}
}};
globalThis.__flush = () => new Promise((resolve) => setTimeout(resolve, 0));

// Nós do template backup/index.html (cartão de sincronização com URL).
for (const id of {json.dumps(_NODE_IDS)}) {{
    __nodes[id] = new FakeNode("span");
}}
__nodes["backup-sync-card"] = new FakeNode("article");
__nodes["backup-sync-card"].setAttribute("data-status-url", "/backup/status.json");

{script.get("extra_setup", "")}
require({json.dumps(str(BACKUP_JS))});
(async () => {{
    const result = await {script.get("evaluate")};
    console.log(JSON.stringify(result));
}})().catch((err) => {{
    console.error(err && err.stack ? err.stack : err);
    process.exit(1);
}});
"""
    js_file = tmp_path / "backup_status_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"backup_status.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _payload(**overrides):
    """Payload completo de /backup/status.json com substituições opcionais."""
    base = {
        "running": True,
        "last_result": "Fase B concluída.",
        "last_run": "25/12/2026 21:00:00",
        "counts": {"pending": 3, "uploaded": 10, "purged": 2},
        "rclone_installed": True,
        "disk_free_gb": 12.3,
        "last_session": {
            "id": 1,
            "status": "completed",
            "triggered_by": "ui",
            "started_at": "25/12/2026 20:55:00",
            "verified_files": 7,
        },
        "seestar_usb": {
            "running": False,
            "status": "idle",
            "last_result": "Nenhuma transferência efetuada.",
            "last_run": None,
            "last_count": 0,
        },
        "seestar_wifi": {
            "running": True,
            "status": "running",
            "last_result": "A transferir...",
            "last_run": "25/12/2026 21:05:00",
            "last_count": 0,
        },
    }
    base.update(overrides)
    return base


def _payload_setup(payload):
    """Pré-regista ``__fetchData`` antes do require (arranque imediato)."""
    return f"globalThis.__fetchData = {json.dumps(payload)};"


def test_arranque_renderiza_todos_os_cartoes(node, tmp_path):
    """O carregamento imediato faz fetch e reflecte o estado dos cartões."""
    payload = _payload()
    result = _run_backup_js(
        node,
        {
            "extra_setup": _payload_setup(payload),
            "evaluate": """(async () => {
                await __flush();
                const n = __nodes;
                return {
                    fetchCalls: __fetchCalls.length,
                    syncStatus: n["backup-sync-status"].textContent,
                    syncResult: n["backup-sync-result"].textContent,
                    syncLastrun: n["backup-sync-lastrun"].textContent,
                    syncBtnDisabled: n["backup-sync-btn"].disabled,
                    usbStatus: n["backup-usb-status"].textContent,
                    usbResult: n["backup-usb-result"].textContent,
                    usbLastrun: n["backup-usb-lastrun"].textContent,
                    usbBtnDisabled: n["backup-usb-btn"].disabled,
                    wifiStatus: n["backup-wifi-status"].textContent,
                    wifiLastrun: n["backup-wifi-lastrun"].textContent,
                    wifiBtnDisabled: n["backup-wifi-btn"].disabled,
                    pending: n["backup-count-pending"].textContent,
                    uploaded: n["backup-count-uploaded"].textContent,
                    purged: n["backup-count-purged"].textContent,
                    disk: n["backup-disk-free"].textContent,
                    session: n["backup-last-session"].textContent,
                    intervals: __intervals.length,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["fetchCalls"] == 1
    assert result["syncStatus"] == "A sincronizar..."
    assert result["syncResult"] == "Fase B concluída."
    assert result["syncLastrun"] == "25/12/2026 21:00:00"
    assert result["syncBtnDisabled"] is True
    # USB parado: rótulo "Inativo", sem última execução ("Nunca"), botão ativo.
    assert result["usbStatus"] == "Inativo"
    assert result["usbResult"] == "Nenhuma transferência efetuada."
    assert result["usbLastrun"] == "Nunca"
    assert result["usbBtnDisabled"] is False
    # WiFi a correr: rótulo traduzido e botão desactivado.
    assert result["wifiStatus"] == "A transferir..."
    assert result["wifiLastrun"] == "25/12/2026 21:05:00"
    assert result["wifiBtnDisabled"] is True
    # Cartão do pipeline.
    assert result["pending"] == "3"
    assert result["uploaded"] == "10"
    assert result["purged"] == "2"
    assert result["disk"] == "12.3 GB"
    assert result["session"] == "completed · ui · 25/12/2026 20:55:00 · 7 ficheiros verificados"
    assert result["intervals"] == 1


def test_polling_actualiza_estado_quando_tarefa_termina(node, tmp_path):
    """Um ciclo de polling com running=false repõe os rótulos e o botão."""
    payload = _payload()
    result = _run_backup_js(
        node,
        {
            "extra_setup": _payload_setup(payload),
            "evaluate": """(async () => {
                await __flush();
                // Segundo ciclo com o backup concluído.
                __fetchData = Object.assign({}, __fetchData, {
                    running: false,
                    last_result: "Tudo verificado.",
                });
                await __poll();
                await __flush();
                return {
                    syncStatus: __nodes["backup-sync-status"].textContent,
                    syncResult: __nodes["backup-sync-result"].textContent,
                    syncBtnDisabled: __nodes["backup-sync-btn"].disabled,
                    fetchCalls: __fetchCalls.length,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["fetchCalls"] == 2
    assert result["syncStatus"] == "Parado"
    assert result["syncResult"] == "Tudo verificado."
    assert result["syncBtnDisabled"] is False


def test_separador_escondido_pausa_e_voltar_retoma(node, tmp_path):
    """visibilitychange escondido limpa o timer; visível volta a arrancar."""
    payload = _payload()
    result = _run_backup_js(
        node,
        {
            "extra_setup": _payload_setup(payload),
            "evaluate": """(async () => {
                await __flush();
                document.visibilityState = "hidden";
                __fireVisibility();
                const cleared = __intervals[0].cleared;
                document.visibilityState = "visible";
                __fireVisibility();
                await __flush();
                return {
                    cleared,
                    intervals: __intervals.length,
                    fetchCalls: __fetchCalls.length,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["cleared"] is True
    assert result["intervals"] == 2  # um novo ciclo após retomar
    # 1 do arranque + 1 do refresh imediato ao retomar.
    assert result["fetchCalls"] == 2


def test_pedido_em_curso_nao_sobreposiciona(node, tmp_path):
    """Com inFlight activo, ciclos adicionais são ignorados até resolver."""
    payload = _payload()
    result = _run_backup_js(
        node,
        {
            "extra_setup": 'globalThis.__fetchMode = "deferred";',
            "evaluate": """(async () => {
                // O arranque deixou um pedido pendente (deferred).
                await __poll();
                await __poll();
                const during = __fetchCalls.length;
                __resolveFetch({payload});
                await __flush();
                return {
                    during,
                    after: __fetchCalls.length,
                    syncStatus: __nodes["backup-sync-status"].textContent,
                };
            })()""".replace("{payload}", json.dumps(payload)),
        },
        tmp_path,
    )
    assert result["during"] == 1  # só o arranque; os polls sobrepostos foram ignorados
    assert result["after"] == 1
    assert result["syncStatus"] == "A sincronizar..."


def test_falha_de_rede_mantem_estado_e_tenta_de_novo(node, tmp_path):
    """fetch rejeitado não rebenta; o ciclo seguinte volta a tentar."""
    payload = _payload()
    result = _run_backup_js(
        node,
        {
            "extra_setup": _payload_setup(payload) + 'globalThis.__fetchMode = "reject";',
            "evaluate": """(async () => {
                await __flush();  // arranque: fetch rejeitado
                __fetchMode = "ok";
                await __poll();
                await __flush();
                return {
                    fetchCalls: __fetchCalls.length,
                    syncStatus: __nodes["backup-sync-status"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["fetchCalls"] == 2
    assert result["syncStatus"] == "A sincronizar..."


def test_resposta_nao_ok_nao_renderiza(node, tmp_path):
    """res.ok=false (ex.: 403) não altera o DOM."""
    payload = _payload()
    result = _run_backup_js(
        node,
        {
            "extra_setup": _payload_setup(payload) + 'globalThis.__fetchMode = "bad";',
            "evaluate": """(async () => {
                await __flush();
                return {
                    syncStatus: __nodes["backup-sync-status"].textContent,
                    pending: __nodes["backup-count-pending"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["syncStatus"] == ""
    assert result["pending"] == ""


def test_sem_cartao_de_sincronizacao_o_script_nao_arranca(node, tmp_path):
    """Sem #backup-sync-card/data-status-url o IIFE sai: sem fetch nem timer."""
    result = _run_backup_js(
        node,
        {
            "extra_setup": "delete __nodes['backup-sync-card'];",
            "evaluate": """(async () => {
                await __flush();
                return {
                    fetchCalls: __fetchCalls.length,
                    intervals: __intervals.length,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["fetchCalls"] == 0
    assert result["intervals"] == 0


def test_campos_em_falta_regridam_para_valores_neutros(node, tmp_path):
    """counts/disk/last_session em falta usam 0, "—" e a frase "sem sessões"."""
    result = _run_backup_js(
        node,
        {
            "extra_setup": _payload_setup(
                {
                    "running": False,
                    "last_result": None,
                    "last_run": None,
                    "disk_free_gb": None,
                    "last_session": None,
                }
            ),
            "evaluate": """(async () => {
                await __flush();
                return {
                    pending: __nodes["backup-count-pending"].textContent,
                    disk: __nodes["backup-disk-free"].textContent,
                    session: __nodes["backup-last-session"].textContent,
                    syncLastrun: __nodes["backup-sync-lastrun"].textContent,
                };
            })()""",
        },
        tmp_path,
    )
    assert result["pending"] == "0"
    assert result["disk"] == "—"
    assert result["session"] == "Sem sessões registadas."
    assert result["syncLastrun"] == "Nunca"
