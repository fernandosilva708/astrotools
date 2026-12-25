// SPDX-License-Identifier: GPL-2.0-only
// Controlo remoto do telescópio Seestar (endpoints Alpaca/REST
// /backup/seestar/status e /backup/seestar/action). Página de backup: só os
// administradores veem o cartão, portanto se os elementos não existirem
// (utilizador comum) o módulo sai antecipadamente.
// As chamadas t() seguem o padrão de iss.js: i18n.js é carregado com defer
// antes deste script, logo a função t() está sempre definida aqui.
(function () {
    "use strict";

    const statusEl = document.getElementById("seestar-remote-status");
    const detailsEl = document.getElementById("seestar-remote-details");
    const resultEl = document.getElementById("seestar-remote-result");
    const checkBtn = document.getElementById("seestar-remote-check");
    if (!statusEl || !resultEl || !checkBtn) {
        return;
    }

    function getCsrfToken() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute("content") : "";
    }

    // Mensagem do servidor: prioriza a chave traduzível (error_key); a
    // mensagem PT é a reserva para erros dinâmicos (ex. str(exc)). Devolve
    // "" quando o payload não traz mensagem, para o chamador aplicar a sua
    // chave de reserva literal.
    function serverMessage(data) {
        if (data.error_key) {
            return t(data.error_key);
        }
        return data.error || "";
    }

    // Linha de detalhes do estado: movimento, rastreamento e coordenadas
    // atuais devolvidos por /backup/seestar/status. O elemento é opcional
    // (cartões antigos sem esta linha continuam a funcionar); sem status
    // (desligado/erro) a linha é limpa. DOM seguro: apenas textContent.
    function renderDetails(status) {
        if (!detailsEl) {
            return;
        }
        if (!status) {
            detailsEl.textContent = "";
            return;
        }
        const parts = [];
        if (status.slewing) {
            parts.push(t("seestar_remote_slewing"));
        }
        parts.push(
            status.tracking
                ? t("seestar_remote_tracking_on")
                : t("seestar_remote_tracking_off")
        );
        if (typeof status.ra === "number" && typeof status.dec === "number") {
            parts.push(
                t("seestar_remote_coords", {
                    ra: status.ra.toFixed(2),
                    dec: status.dec.toFixed(2),
                })
            );
        }
        detailsEl.textContent = parts.join(" · ");
    }

    async function refreshStatus() {
        checkBtn.setAttribute("aria-busy", "true");
        try {
            const res = await fetch(checkBtn.getAttribute("data-status-url"));
            const data = await res.json();
            if (data.connected) {
                statusEl.textContent = t("seestar_remote_connected");
                renderDetails(data.status);
            } else {
                statusEl.textContent =
                    serverMessage(data) || t("seestar_remote_disconnected");
                renderDetails(null);
            }
        } catch (e) {
            // Falha de rede ou resposta não JSON: o telescópio não respondeu.
            statusEl.textContent = t("seestar_remote_disconnected");
            renderDetails(null);
        } finally {
            checkBtn.removeAttribute("aria-busy");
        }
    }

    checkBtn.addEventListener("click", refreshStatus);

    document.querySelectorAll("[data-seestar-action]").forEach((btn) => {
        btn.addEventListener("click", async function () {
            const action = btn.getAttribute("data-seestar-action");
            const payload = { action };
            if (action === "capture") {
                const exposure = document.getElementById("seestar-exposure");
                payload.exposure = exposure ? parseFloat(exposure.value) : 30;
            } else if (action === "slew") {
                const ra = document.getElementById("seestar-ra");
                const dec = document.getElementById("seestar-dec");
                payload.ra = ra ? parseFloat(ra.value) : null;
                payload.dec = dec ? parseFloat(dec.value) : null;
            }
            btn.setAttribute("aria-busy", "true");
            try {
                const res = await fetch(btn.getAttribute("data-action-url"), {
                    method: "POST",
                    headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
                    body: JSON.stringify(payload),
                });
                const data = await res.json();
                resultEl.textContent = data.ok
                    ? t("seestar_remote_ok")
                    : serverMessage(data) || t("seestar_remote_failed");
            } catch (e) {
                resultEl.textContent = t("seestar_comm_error");
            } finally {
                btn.removeAttribute("aria-busy");
            }
        });
    });
})();