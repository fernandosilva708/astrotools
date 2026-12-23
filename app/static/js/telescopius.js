// SPDX-License-Identifier: GPL-2.0-only
// Frontend do proxy Telescopius (R1-2): pedidos via /telescopius/proxy com
// apresentação segura do conteúdo (DOM criado programaticamente, sem innerHTML).
(function () {
    "use strict";

    const form = document.getElementById("telescopius-form");
    if (!form) {
        return;
    }

    const pathInput = document.getElementById("telescopius-path");
    const status = document.getElementById("telescopius-status");
    const result = document.getElementById("telescopius-result");
    const button = form.querySelector("button[type=submit]");

    // Tradução com recurso ao motor i18n global (t()), com alternativa em PT.
    function t(key, fallback) {
        if (typeof window.t === "function") {
            const value = window.t(key);
            if (value && value !== key) {
                return value;
            }
        }
        return fallback;
    }

    function setStatus(message) {
        status.textContent = message || "";
    }

    function clearResult() {
        result.textContent = "";
        while (result.firstChild) {
            result.removeChild(result.firstChild);
        }
        result.hidden = true;
    }

    // Aceita caminhos ("/alvo") ou URLs completas; o proxy só encaminha o caminho.
    function extractPath(raw) {
        if (/^https?:\/\//i.test(raw)) {
            try {
                return new URL(raw).pathname;
            } catch (e) {
                return null;
            }
        }
        return raw;
    }

    function renderImage(proxyUrl) {
        clearResult();
        const img = document.createElement("img");
        img.src = proxyUrl;
        img.alt = t("telescopius_image_alt", "Imagem do Telescopius");
        img.style.maxWidth = "100%";
        result.appendChild(img);
        result.hidden = false;
    }

    function renderJson(text) {
        clearResult();
        let formatted = text;
        try {
            formatted = JSON.stringify(JSON.parse(text), null, 2);
        } catch (e) {
            // Mantém o texto original se não for JSON válido.
        }
        const pre = document.createElement("pre");
        pre.textContent = formatted;
        result.appendChild(pre);
        result.hidden = false;
    }

    function renderHtml(text) {
        clearResult();
        // DOMParser não executa scripts; o conteúdo é apresentado apenas como texto.
        const doc = new DOMParser().parseFromString(text, "text/html");
        if (doc.title) {
            const heading = document.createElement("strong");
            heading.textContent = doc.title;
            result.appendChild(heading);
        }
        const bodyText = (doc.body ? doc.body.innerText || doc.body.textContent : "") || "";
        const excerpt = bodyText.replace(/\s+/g, " ").trim().slice(0, 2000);
        const pre = document.createElement("pre");
        pre.textContent = excerpt || t("telescopius_empty", "(sem conteúdo legível)");
        result.appendChild(pre);
        result.hidden = false;
    }

    form.addEventListener("submit", function (event) {
        event.preventDefault();
        const raw = (pathInput.value || "").trim();
        if (!raw) {
            return;
        }
        const path = extractPath(raw);
        if (!path) {
            setStatus(t("telescopius_invalid_url", "URL inválida."));
            return;
        }

        clearResult();
        setStatus(t("telescopius_loading", "A carregar…"));
        if (button) {
            button.setAttribute("aria-busy", "true");
        }

        const proxyUrl =
            "/telescopius/proxy?path=" + encodeURIComponent(path.startsWith("/") ? path : "/" + path);

        fetch(proxyUrl, { credentials: "same-origin", headers: { "Accept": "*/*" } })
            .then(function (response) {
                if (!response.ok) {
                    throw new Error("HTTP " + response.status);
                }
                const contentType = (response.headers.get("content-type") || "").toLowerCase();
                if (contentType.indexOf("image/") === 0) {
                    // Imagens são carregadas diretamente pelo browser (mesma origem, CSP 'self').
                    renderImage(proxyUrl);
                    setStatus("");
                    return null;
                }
                return response.text().then(function (text) {
                    if (contentType.indexOf("application/json") !== -1) {
                        renderJson(text);
                    } else {
                        renderHtml(text);
                    }
                    setStatus(t("telescopius_loaded", "Conteúdo carregado."));
                    return null;
                });
            })
            .catch(function () {
                clearResult();
                setStatus(t("telescopius_error", "Erro ao contactar o Telescopius. Tente novamente."));
            })
            .finally(function () {
                if (button) {
                    button.removeAttribute("aria-busy");
                }
            });
    });
})();