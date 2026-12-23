// SPDX-License-Identifier: GPL-2.0-only
// Gestão semântica e acessível do menu móvel (R2-2: movido do bloco <script>
// interno de base.html para ficheiro estático dedicado).
(function () {
    "use strict";

    document.addEventListener("DOMContentLoaded", function () {
        const toggleBtn = document.getElementById("mobileNavToggle");
        const navMenu = document.getElementById("mainNavMenu");

        if (toggleBtn && navMenu) {
            toggleBtn.addEventListener("click", function () {
                const isOpen = navMenu.classList.toggle("is-open");
                toggleBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
                toggleBtn.querySelector("span").textContent = isOpen ? "✕" : "☰";
            });

            // Fecha o menu ao pressionar a tecla Escape
            document.addEventListener("keydown", function (event) {
                if (event.key === "Escape" && navMenu.classList.contains("is-open")) {
                    navMenu.classList.remove("is-open");
                    toggleBtn.setAttribute("aria-expanded", "false");
                    toggleBtn.querySelector("span").textContent = "☰";
                    toggleBtn.focus();
                }
            });
        }
    });
})();