// SPDX-License-Identifier: GPL-2.0-only
// Comportamentos da página de configurações (R2-2: movido do <script> interno).
// Teste da ligação à API do Astrometry.net com DOM seguro (textContent).
(function () {
    "use strict";

    const btn = document.getElementById("btn-test-astrometry");
    if (!btn) {
        return;
    }
    const resultDiv = document.getElementById("astrometry-test-result");
    const testUrl = btn.getAttribute("data-test-url");

    function getCsrfToken() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute("content") : "";
    }

    function showResult(ok, text) {
        if (!resultDiv) {
            return;
        }
        resultDiv.style.display = "block";
        resultDiv.style.color = ok
            ? "var(--pico-ins-color, #2e7d32)"
            : "var(--pico-del-color, #c62828)";
        resultDiv.textContent = (ok ? "✔ " : "✖ ") + text;
    }

    btn.addEventListener("click", function () {
        btn.setAttribute("aria-busy", "true");
        if (resultDiv) {
            resultDiv.style.display = "none";
        }

        fetch(testUrl, {
            method: "POST",
            headers: {
                "X-CSRFToken": getCsrfToken(),
                "Content-Type": "application/json",
            },
        })
            .then((response) => response.json())
            .then((data) => {
                btn.removeAttribute("aria-busy");
                if (data.success) {
                    showResult(true, data.message || "");
                } else {
                    showResult(false, data.message || "Erro desconhecido.");
                }
            })
            .catch(() => {
                btn.removeAttribute("aria-busy");
                showResult(false, "Erro de comunicação com o servidor local.");
            });
    });
})();