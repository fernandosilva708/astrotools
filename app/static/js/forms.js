// SPDX-License-Identifier: GPL-2.0-only
// Comportamentos globais de formulários (R2-2): substitui os handlers inline
// onsubmit/onclick por delegação de eventos.
//
// - submit: marca o botão de submissão com aria-busy="true" (feedback de
//   tarefas lentas), salvo cancelamento por confirmação.
// - data-confirm (em botões): pede confirmação antes de submeter o formulário.
// - data-confirm-i18n (em formulários): confirmação com chave de tradução.
// - data-form-field + data-form-value (em botões): define o valor de um campo
//   do formulário antes da submissão (ex: location_id oculto).
(function () {
    "use strict";

    document.addEventListener("submit", function (event) {
        const form = event.target;
        if (!form || !("querySelector" in form)) {
            return;
        }
        const confirmKey = form.getAttribute("data-confirm-i18n");
        if (confirmKey) {
            const message =
                typeof window.t === "function" ? window.t(confirmKey) : confirmKey;
            if (!window.confirm(message)) {
                event.preventDefault();
                return;
            }
        }
        const button = form.querySelector("button[type=submit]") ||
            form.querySelector("button:not([type=button])");
        if (button) {
            button.setAttribute("aria-busy", "true");
        }
    });

    document.addEventListener("click", function (event) {
        const target = event.target;
        if (!target || !("closest" in target)) {
            return;
        }

        const confirmButton = target.closest("[data-confirm], [data-confirm-i18n]");
        if (confirmButton) {
            // Preferir a chave de tradução (data-confirm-i18n); o literal em
            // data-confirm serve de reserva caso o motor i18n não esteja ativo.
            const confirmKey = confirmButton.getAttribute("data-confirm-i18n");
            const message =
                confirmKey && typeof window.t === "function"
                    ? window.t(confirmKey)
                    : confirmButton.getAttribute("data-confirm") || confirmKey || "";
            if (!window.confirm(message)) {
                event.preventDefault();
                return;
            }
        }

        const fieldButton = target.closest("[data-form-field]");
        if (fieldButton && fieldButton.form) {
            const fieldName = fieldButton.getAttribute("data-form-field");
            const field = fieldButton.form.elements ? fieldButton.form.elements[fieldName] : null;
            if (field) {
                field.value = fieldButton.getAttribute("data-form-value") || "";
            }
        }
    });
})();