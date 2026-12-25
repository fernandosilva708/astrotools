// SPDX-License-Identifier: GPL-2.0-only
// Alternância de tema claro/escuro (R2-8).
//
// Pré-pintura: o <head> do base.html carrega este ficheiro com `defer` antes
// de i18n.js/translations.js; como o defer preserva a ordem de execução, o
// tema é aplicado antes da primeira pintura — sem flash do tema errado.
//
// Fontes de verdade: (1) escolha manual do utilizador em localStorage
// ("theme": "light" | "dark"); (2) em alternativa, a preferência do sistema
// (prefers-color-scheme). O botão do header alterna e persiste a escolha.
(function () {
    "use strict";

    const STORAGE_KEY = "theme";

    function getStoredTheme() {
        try {
            return localStorage.getItem(STORAGE_KEY);
        } catch (exc) {
            return null; // localStorage indisponível (modo privado restrito, etc.)
        }
    }

    function systemPrefersDark() {
        return (
            typeof matchMedia === "function" &&
            matchMedia("(prefers-color-scheme: dark)").matches
        );
    }

    function resolvedTheme() {
        const stored = getStoredTheme();
        if (stored === "light" || stored === "dark") {
            return stored;
        }
        return systemPrefersDark() ? "dark" : "light";
    }

    function applyTheme(theme) {
        document.documentElement.setAttribute("data-theme", theme);
        const btn = document.getElementById("themeToggle");
        if (!btn) {
            return;
        }
        const dark = theme === "dark";
        btn.setAttribute("aria-pressed", dark ? "true" : "false");
        const icon = btn.querySelector(".theme-icon");
        if (icon) {
            icon.textContent = dark ? "☀️" : "🌙";
        }
    }

    // Tema inicial antes da primeira pintura (este ficheiro é o primeiro
    // <script defer> do <head>).
    applyTheme(resolvedTheme());

    document.addEventListener("DOMContentLoaded", function () {
        // Sincroniza o botão com o tema resolvido (o DOM já existe agora).
        applyTheme(resolvedTheme());
        const btn = document.getElementById("themeToggle");
        if (!btn) {
            return;
        }
        btn.addEventListener("click", function () {
            const next =
                document.documentElement.getAttribute("data-theme") === "dark"
                    ? "light"
                    : "dark";
            try {
                localStorage.setItem(STORAGE_KEY, next);
            } catch (exc) {
                // Sem persistência: o tema continua a aplicar-se na página.
            }
            applyTheme(next);
        });
    });
})();