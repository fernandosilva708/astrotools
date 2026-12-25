// SPDX-License-Identifier: GPL-2.0-only
// Página das efemérides da ISS (R2-2: movido do <script> interno).
// O endpoint é lido de data-calc-url no botão (evita <script> inline).
(function () {
    "use strict";

    const btn = document.getElementById("btn-calc-iss");
    if (!btn) {
        return;
    }

    function getCsrfToken() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute("content") : "";
    }

    btn.addEventListener("click", async function () {
        const target = document.getElementById("target").value;
        const results = document.getElementById("results");
        btn.setAttribute("aria-busy", "true");
        try {
            const res = await fetch(btn.getAttribute("data-calc-url"), {
                method: "POST",
                headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
                body: JSON.stringify({ target }),
            });
            const data = await res.json();
            results.textContent =
                data.status === "success"
                    ? `${t("eph_distance")}: ${data.distance_au} AU`
                    : `${t("generic_error")}: ${data.message || t("generic_error_unknown")}`;
        } catch (e) {
            results.textContent = `${t("generic_error")}: ${t("generic_error_comm")}`;
        } finally {
            btn.removeAttribute("aria-busy");
        }
    });
})();