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
        resultDiv.hidden = false;
        resultDiv.style.color = ok
            ? "var(--pico-ins-color, #2e7d32)"
            : "var(--pico-del-color, #c62828)";
        resultDiv.textContent = (ok ? "✔ " : "✖ ") + text;
    }

    btn.addEventListener("click", function () {
        btn.setAttribute("aria-busy", "true");
        if (resultDiv) {
            resultDiv.hidden = true;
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
                // error_key permite traduzir as mensagens fixas do servidor;
                // as mensagens dinâmicas de diagnóstico mantêm-se em PT.
                const message =
                    data.error_key && typeof t === "function"
                        ? t(data.error_key)
                        : data.message;
                if (data.success) {
                    showResult(true, message || "");
                } else {
                    showResult(false, message || t("generic_error_unknown"));
                }
            })
            .catch(() => {
                btn.removeAttribute("aria-busy");
                showResult(false, t("generic_error_comm"));
            });
    });
})();