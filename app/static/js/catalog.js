/**
 * catalog.js — Comportamento dedicado da página do catálogo celeste (R1-3).
 *
 * Evita handlers inline nos templates (dívida de CSP): a confirmação de
 * eliminação é ligada via JavaScript às formulários com `data-confirm-delete`,
 * cujo valor é o nome do alvo a remover.
 */

document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('form[data-confirm-delete]').forEach((form) => {
        form.addEventListener('submit', (event) => {
            const targetName = form.getAttribute('data-confirm-delete') || 'este alvo';
            // Mensagem traduzível via chave i18n com interpolação {nome};
            // o literal PT fica como reserva caso o motor i18n não esteja ativo.
            const message = typeof t === "function"
                ? t("catalog_delete_confirm", { nome: targetName })
                : `Eliminar "${targetName}" do catálogo? Esta ação não pode ser anulada.`;
            if (!window.confirm(message)) {
                event.preventDefault();
            }
        });
    });
});