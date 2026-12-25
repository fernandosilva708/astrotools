# SPDX-License-Identifier: GPL-2.0-only
"""Testes da confirmação de eliminação do catálogo ``app/static/js/catalog.js``.

O ``catalog.js`` (R1-3) liga via JavaScript a confirmação de eliminação dos
formulários com ``data-confirm-delete`` (valor = nome do alvo), evitando
handlers inline nos templates (dívida de CSP). A mensagem usa a chave i18n
``catalog_delete_confirm`` com interpolação ``{nome}`` quando o motor de
traduções está ativo, com reserva literal em PT-PT. Estes testes executam o
script num DOM simulado via Node (mesmo padrão de ``tests/test_theme_js.py``).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CATALOG_JS = ROOT / "app" / "static" / "js" / "catalog.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_catalog_js(node: str, script: dict[str, object], tmp_path) -> object:
    """Executa ``script`` num DOM simulado com catalog.js carregado.

    O harness é gravado num ficheiro ``.js`` temporário (e não passado por
    ``-e``) porque o conteúdo inclui aspas, newlines e acentos; devolve o
    stdout como JSON (o harness imprime o resultado).
    """
    harness = f"""
const docListeners = {{}};
let confirmAnswer = true;
const confirmMessages = [];
global.window = {{
    confirm: (msg) => {{
        confirmMessages.push(msg);
        return confirmAnswer;
    }},
}};
globalThis.__setConfirm = (answer) => {{
    confirmAnswer = answer;
}};
globalThis.__confirmMessages = () => confirmMessages;

class FakeForm {{
    constructor(attrs) {{
        this.attrs = Object.assign({{}}, attrs || {{}});
        this.listeners = {{}};
    }}
    getAttribute(name) {{
        return name in this.attrs ? this.attrs[name] : null;
    }}
    addEventListener(ev, fn) {{
        this.listeners[ev] = fn;
    }}
}}
const forms = [];
globalThis.__makeForm = (attrs) => {{
    const form = new FakeForm(attrs);
    forms.push(form);
    return form;
}};
global.document = {{
    addEventListener: (ev, fn) => {{
        docListeners[ev] = fn;
    }},
    querySelectorAll: (sel) =>
        sel === "form[data-confirm-delete]"
            ? forms.filter((f) => "data-confirm-delete" in f.attrs)
            : [],
}};
globalThis.__fireDOM = () => {{
    if (docListeners["DOMContentLoaded"]) docListeners["DOMContentLoaded"]();
}};
globalThis.__submit = (form) => {{
    let prevented = false;
    if (form.listeners.submit) {{
        form.listeners.submit({{preventDefault: () => {{ prevented = true; }}}});
    }}
    return prevented;
}};

require({json.dumps(str(CATALOG_JS))});
{script.get("extra_setup", "")}
const result = {script.get("evaluate")};
console.log(JSON.stringify(result));
"""
    js_file = tmp_path / "catalog_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"catalog.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_confirmacao_traduzida_com_interpolacao(node, tmp_path):
    """Com motor i18n, a mensagem usa a chave catalog_delete_confirm e {nome}."""
    result = _run_catalog_js(
        node,
        {
            "extra_setup": """
globalThis.t = (key, vars) => {
    if (key === "catalog_delete_confirm") return "Eliminar " + vars.nome + "? (traduzido)";
    return key;
};
""",
            "evaluate": """(() => {
                __setConfirm(false);
                const form = __makeForm({"data-confirm-delete": "M31"});
                __fireDOM();
                const prevented = __submit(form);
                return {prevented, messages: __confirmMessages()};
            })()""",
        },
        tmp_path,
    )
    assert result == {"prevented": True, "messages": ["Eliminar M31? (traduzido)"]}


def test_confirmacao_aceite_nao_interrompe(node, tmp_path):
    """Confirmação aceite permite a submissão do formulário."""
    result = _run_catalog_js(
        node,
        {
            "evaluate": """(() => {
                __setConfirm(true);
                const form = __makeForm({"data-confirm-delete": "M31"});
                __fireDOM();
                return {prevented: __submit(form)};
            })()"""
        },
        tmp_path,
    )
    assert result == {"prevented": False}


def test_reserva_literal_sem_motor_i18n(node, tmp_path):
    """Sem a função t(), a mensagem é a reserva literal em PT-PT."""
    result = _run_catalog_js(
        node,
        {
            "evaluate": """(() => {
                __setConfirm(false);
                const form = __makeForm({"data-confirm-delete": "NGC 7000"});
                __fireDOM();
                const prevented = __submit(form);
                return {prevented, messages: __confirmMessages()};
            })()"""
        },
        tmp_path,
    )
    assert result == {
        "prevented": True,
        "messages": ['Eliminar "NGC 7000" do catálogo? Esta ação não pode ser anulada.'],
    }


def test_valor_vazio_usa_generico(node, tmp_path):
    """data-confirm-delete sem valor usa o alvo genérico "este alvo"."""
    result = _run_catalog_js(
        node,
        {
            "evaluate": """(() => {
                __setConfirm(false);
                const form = __makeForm({"data-confirm-delete": ""});
                __fireDOM();
                __submit(form);
                return __confirmMessages();
            })()"""
        },
        tmp_path,
    )
    assert result == ['Eliminar "este alvo" do catálogo? Esta ação não pode ser anulada.']


def test_formulario_sem_atributo_fica_ignorado(node, tmp_path):
    """Formulários sem data-confirm-delete não ganham handler de submit."""
    result = _run_catalog_js(
        node,
        {
            "evaluate": """(() => {
                __setConfirm(false);
                const form = __makeForm(null);
                __fireDOM();
                return {
                    temHandler: "submit" in form.listeners,
                    prevented: __submit(form),
                    messages: __confirmMessages(),
                };
            })()"""
        },
        tmp_path,
    )
    assert result == {"temHandler": False, "prevented": False, "messages": []}
