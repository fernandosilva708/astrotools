// SPDX-License-Identifier: GPL-2.0-only
// Página de satélites — cartão "Próximas Passagens".
// O endpoint é lido de data-passes-url no botão (evita <script> inline).
// DOM seguro: a tabela é construída com createElement/textContent, sem
// innerHTML com dados externos.
(function () {
    "use strict";

    const btn = document.getElementById("btn-calc-passes");
    if (!btn) {
        return;
    }

    function getCsrfToken() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute("content") : "";
    }

    function clearNode(node) {
        while (node.firstChild) {
            node.removeChild(node.firstChild);
        }
    }

    function renderPasses(results, data) {
        clearNode(results);
        if (!data.passes || data.passes.length === 0) {
            const empty = document.createElement("p");
            empty.textContent = t("sat_pass_none");
            results.appendChild(empty);
            return;
        }
        const table = document.createElement("table");
        const thead = document.createElement("thead");
        const headRow = document.createElement("tr");
        // Cabeçalhos traduzidos no ponto de uso: chamadas t() literais (a
        // guarda de chaves mortas de i18n só reconhece esse padrão em JS).
        const headers = [
            t("sat_pass_start"),
            t("sat_pass_peak"),
            t("sat_pass_end"),
            t("sat_pass_duration"),
            t("sat_pass_max_alt"),
            t("sat_pass_direction"),
        ];
        headers.forEach(function (label) {
            const th = document.createElement("th");
            th.scope = "col";
            th.textContent = label;
            headRow.appendChild(th);
        });
        thead.appendChild(headRow);
        table.appendChild(thead);

        const tbody = document.createElement("tbody");
        data.passes.forEach(function (item) {
            const row = document.createElement("tr");
            // Direcção cardeal traduzível (az_key) com o azimute em graus.
            const direction = item.az_key ? t(item.az_key) : "";
            const cells = [item.start, item.peak, item.end, item.duration, item.max_altitude];
            cells.forEach(function (value) {
                const td = document.createElement("td");
                td.textContent = value;
                row.appendChild(td);
            });
            const tdDir = document.createElement("td");
            tdDir.textContent = direction + " (" + item.azimuth + ")";
            row.appendChild(tdDir);
            tbody.appendChild(row);
        });
        table.appendChild(tbody);
        results.appendChild(table);
    }

    btn.addEventListener("click", async function () {
        // Na página de satélites o satélite vem do <select>; na página da ISS
        // não há select e o endpoint usa a ISS por omissão (payload vazio).
        const select = document.getElementById("satellite");
        const payload = select ? { satellite: select.value } : {};
        const results = document.getElementById("passes-results");
        btn.setAttribute("aria-busy", "true");
        try {
            const res = await fetch(btn.getAttribute("data-passes-url"), {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
                body: JSON.stringify(payload),
            });
            const data = await res.json();
            // error_key permite traduzir os erros fixos do servidor; sem ele
            // usa a mensagem PT devolvida ou uma chave genérica.
            const detail =
                data.error_key && typeof t === "function"
                    ? t(data.error_key)
                    : data.message || t("generic_error_unknown");
            if (data.status === "success") {
                renderPasses(results, data);
            } else {
                results.textContent = `${t("generic_error")}: ${detail}`;
            }
        } catch (e) {
            results.textContent = `${t("generic_error")}: ${t("generic_error_comm")}`;
        } finally {
            btn.removeAttribute("aria-busy");
        }
    });
})();