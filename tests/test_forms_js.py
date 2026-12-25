# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos comportamentos globais de formulários ``app/static/js/forms.js``.

O ``forms.js`` (R2-2) substitui handlers inline por delegação de eventos:
``aria-busy`` no botão de submissão, confirmações com chave i18n
(``data-confirm-i18n``, com precedência sobre o literal ``data-confirm``) e
preenchimento de campos ocultos (``data-form-field``/``data-form-value``).
Estes testes executam o script num DOM simulado via Node (mesmo padrão de
``tests/test_theme_js.py``).
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FORMS_JS = ROOT / "app" / "static" / "js" / "forms.js"


@pytest.fixture(scope="module")
def node():
    """Binário Node, ou skip defensivo se não estiver disponível no ambiente."""
    if shutil.which("node") is None:
        pytest.skip("node não disponível neste ambiente")
    return shutil.which("node")


def _run_forms_js(node: str, script: dict[str, object], tmp_path) -> object:
    """Executa ``script`` num DOM simulado com forms.js carregado.

    O harness é gravado num ficheiro ``.js`` temporário (e não passado por
    ``-e``) porque o conteúdo inclui aspas, newlines e acentos; devolve o
    stdout como JSON (o harness imprime o resultado).
    """
    harness = f"""
const listeners = {{}};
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

class FakeNode {{
    constructor(tag, attrs) {{
        this.tagName = (tag || "DIV").toUpperCase();
        this.attrs = Object.assign({{}}, attrs || {{}});
        this.children = [];
        this.form = null;
        this.value = undefined;
    }}
    setAttribute(name, value) {{
        this.attrs[name] = String(value);
    }}
    getAttribute(name) {{
        return name in this.attrs ? this.attrs[name] : null;
    }}
    closest(sel) {{
        for (const part of sel.split(",")) {{
            const m = part.trim().match(/^\\[([\\w-]+)\\]$/);
            if (m && m[1] in this.attrs) {{
                return this;
            }}
        }}
        return null;
    }}
    querySelector(sel) {{
        return (
            this.children.find((child) => {{
                if (sel === "button[type=submit]") {{
                    return child.tagName === "BUTTON" && child.getAttribute("type") === "submit";
                }}
                if (sel === "button:not([type=button])") {{
                    return child.tagName === "BUTTON" && child.getAttribute("type") !== "button";
                }}
                return false;
            }}) || null
        );
    }}
}}
function makeForm(attrs, children) {{
    const form = new FakeNode("FORM", attrs);
    form.children = children || [];
    for (const child of form.children) {{
        child.form = form;
    }}
    form.elements = {{}};
    return form;
}}
globalThis.__makeForm = makeForm;
globalThis.__makeNode = (tag, attrs) => new FakeNode(tag, attrs);

global.document = {{
    addEventListener: (ev, fn) => {{
        (listeners[ev] = listeners[ev] || []).push(fn);
    }},
}};

require({json.dumps(str(FORMS_JS))});
globalThis.__fire = (ev, target) => {{
    let prevented = false;
    const event = {{ target, preventDefault: () => {{ prevented = true; }} }};
    (listeners[ev] || []).forEach((fn) => fn(event));
    return prevented;
}};
{script.get("extra_setup", "")}
const result = {script.get("evaluate")};
console.log(JSON.stringify(result));
"""
    js_file = tmp_path / "forms_harness.js"
    js_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        [node, str(js_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"forms.js falhou no harness: {proc.stderr}"
    assert proc.stdout and proc.stdout.strip(), f"harness sem stdout; stderr: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_submit_marca_botao_com_aria_busy(node, tmp_path):
    """Submissão marca o botão de submissão com aria-busy=true."""
    result = _run_forms_js(
        node,
        {
            "evaluate": """(() => {
                const btn = __makeNode("BUTTON", {type: "submit"});
                const form = __makeForm({}, [btn]);
                const prevented = __fire("submit", form);
                return {prevented, busy: btn.getAttribute("aria-busy")};
            })()"""
        },
        tmp_path,
    )
    assert result == {"prevented": False, "busy": "true"}


def test_submit_sem_botao_submissao_nao_falha(node, tmp_path):
    """Formulário sem botão de submissão submete sem erro."""
    result = _run_forms_js(
        node,
        {
            "evaluate": """(() => {
                const form = __makeForm({}, []);
                return {prevented: __fire("submit", form)};
            })()"""
        },
        tmp_path,
    )
    assert result == {"prevented": False}


def test_submit_com_confirmacao_i18n_cancelada(node, tmp_path):
    """data-confirm-i18n no formulário: confirmação recusada impede a submissão."""
    result = _run_forms_js(
        node,
        {
            "extra_setup": 'window.t = (k) => "Mensagem: " + k;',
            "evaluate": """(() => {
                __setConfirm(false);
                const btn = __makeNode("BUTTON", {type: "submit"});
                const form = __makeForm({"data-confirm-i18n": "backup_confirm"}, [btn]);
                const prevented = __fire("submit", form);
                return {
                    prevented,
                    busy: btn.getAttribute("aria-busy"),
                    messages: __confirmMessages(),
                };
            })()""",
        },
        tmp_path,
    )
    assert result == {"prevented": True, "busy": None, "messages": ["Mensagem: backup_confirm"]}


def test_submit_com_confirmacao_i18n_aceite(node, tmp_path):
    """Confirmação aceite: a submissão decorre e o botão fica aria-busy."""
    result = _run_forms_js(
        node,
        {
            "extra_setup": 'window.t = (k) => "Mensagem: " + k;',
            "evaluate": """(() => {
                __setConfirm(true);
                const btn = __makeNode("BUTTON", {type: "submit"});
                const form = __makeForm({"data-confirm-i18n": "backup_confirm"}, [btn]);
                const prevented = __fire("submit", form);
                return {prevented, busy: btn.getAttribute("aria-busy")};
            })()""",
        },
        tmp_path,
    )
    assert result == {"prevented": False, "busy": "true"}


def test_submit_confirmacao_sem_motor_i18n_usa_chave(node, tmp_path):
    """Sem window.t, a mensagem da confirmação é a própria chave."""
    result = _run_forms_js(
        node,
        {
            "evaluate": """(() => {
                __setConfirm(false);
                const form = __makeForm({"data-confirm-i18n": "backup_confirm"}, []);
                __fire("submit", form);
                return __confirmMessages();
            })()"""
        },
        tmp_path,
    )
    assert result == ["backup_confirm"]


def test_clique_confirm_i18n_tem_precedencia_sobre_literal(node, tmp_path):
    """Com as duas variantes, a chave i18n (traduzida) vence o literal."""
    result = _run_forms_js(
        node,
        {
            "extra_setup": 'window.t = (k) => "Mensagem: " + k;',
            "evaluate": """(() => {
                __setConfirm(false);
                const btn = __makeNode("BUTTON", {
                    "data-confirm": "Literal PT",
                    "data-confirm-i18n": "backup_confirm",
                });
                const prevented = __fire("click", btn);
                return {prevented, messages: __confirmMessages()};
            })()""",
        },
        tmp_path,
    )
    assert result == {"prevented": True, "messages": ["Mensagem: backup_confirm"]}


def test_clique_confirm_literal_sem_motor_i18n(node, tmp_path):
    """Sem window.t, o literal data-confirm serve de reserva."""
    result = _run_forms_js(
        node,
        {
            "evaluate": """(() => {
                __setConfirm(false);
                const btn = __makeNode("BUTTON", {"data-confirm": "Literal PT"});
                const prevented = __fire("click", btn);
                return {prevented, messages: __confirmMessages()};
            })()"""
        },
        tmp_path,
    )
    assert result == {"prevented": True, "messages": ["Literal PT"]}


def test_clique_confirm_aceite_nao_interrompe(node, tmp_path):
    """Confirmação aceite no clique não chama preventDefault."""
    result = _run_forms_js(
        node,
        {
            "evaluate": """(() => {
                __setConfirm(true);
                const btn = __makeNode("BUTTON", {"data-confirm": "Literal PT"});
                return {prevented: __fire("click", btn)};
            })()"""
        },
        tmp_path,
    )
    assert result == {"prevented": False}


def test_clique_form_field_define_valor_do_campo(node, tmp_path):
    """data-form-field preenche o campo do formulário antes da submissão."""
    result = _run_forms_js(
        node,
        {
            "evaluate": """(() => {
                const form = __makeForm({}, []);
                form.elements = {location_id: {value: ""}, outro: {value: "x"}};
                const btn = __makeNode("BUTTON", {
                    "data-form-field": "location_id",
                    "data-form-value": "42",
                });
                btn.form = form;
                __fire("click", btn);
                const semValor = __makeNode("BUTTON", {"data-form-field": "outro"});
                semValor.form = form;
                __fire("click", semValor);
                const inexistente = __makeNode("BUTTON", {
                    "data-form-field": "nao_existe",
                    "data-form-value": "1",
                });
                inexistente.form = form;
                __fire("click", inexistente);
                return {
                    location: form.elements.location_id.value,
                    outro: form.elements.outro.value,
                };
            })()"""
        },
        tmp_path,
    )
    assert result == {"location": "42", "outro": ""}


def test_alvos_invalidos_nao_provocam_erro(node, tmp_path):
    """Alvos sem querySelector/closest são ignorados sem exceção."""
    result = _run_forms_js(
        node,
        {
            "evaluate": """({
                submit: __fire("submit", {}),
                click: __fire("click", {}),
            })"""
        },
        tmp_path,
    )
    assert result == {"submit": False, "click": False}
