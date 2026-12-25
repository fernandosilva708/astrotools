// SPDX-License-Identifier: GPL-2.0-only
// Página de meteorologia (R2-2: movido do <script> interno).
// O endpoint é lido de data-api-url no select (evita <script> inline).
(function () {
    "use strict";

    const select = document.getElementById("location-select");
    if (!select) {
        return;
    }

    function loadWeather() {
        const locId = select.value;
        const loading = document.getElementById("weather-loading");
        const tbody = document.getElementById("weather-tbody");
        loading.hidden = false;
        document.getElementById("weather-content").hidden = true;
        tbody.replaceChildren();
        // Esconde o alerta de cada carregamento: ao trocar de localidade o
        // alerta anterior (céu limpo) não deve persistir sobre dados novos.
        document.getElementById("weather-alerts").hidden = true;

        const apiUrl = select.getAttribute("data-api-url");
        fetch(`${apiUrl}?location_id=${encodeURIComponent(locId)}`)
            .then((response) => response.json())
            .then((data) => {
                if (data.error) {
                    // error_key traduzível (i18n); sem ele mantém-se a fallback PT.
                    loading.textContent = data.error_key
                        ? t(data.error_key)
                        : `${t("generic_error")}: ${data.error}`;
                    return;
                }
                loading.hidden = true;
                document.getElementById("weather-content").hidden = false;
                document.getElementById("weather-source").textContent = data.source;
                document.getElementById("weather-last-update").textContent =
                    data.last_update_local || new Date(data.last_update).toLocaleString();

                const createCell = (text) => {
                    const td = document.createElement("td");
                    td.textContent = text == null ? "" : String(text);
                    return td;
                };

                // Controla que apenas o primeiro horário limpo dispara o alerta.
                let alertShown = false;

                data.forecast.forEach((f) => {
                    const tr = document.createElement("tr");
                    const cloudsCell = document.createElement("td");
                    const progress = document.createElement("progress");
                    progress.value = f.clouds;
                    progress.max = 100;
                    cloudsCell.append(progress, document.createTextNode(` ${f.clouds}%`));
                    // Rótulos de seeing/transparência traduzíveis via chave i18n
                    // (caches antigos sem chave mantêm o rótulo PT devolvido).
                    const seeingLabel = f.seeing_key ? t(f.seeing_key) : f.seeing;
                    const transparencyLabel = f.transparency_key
                        ? t(f.transparency_key)
                        : f.transparency;
                    // Veredicto do céu: célula vazia quando o estado falta
                    // (cache antigo sem dados de nuvens).
                    const skyLabel = f.status_key ? t(f.status_key) : f.status;
                    tr.append(
                        createCell(f.time),
                        cloudsCell,
                        createCell(skyLabel),
                        createCell(f.temp),
                        createCell(f.dew_point),
                        createCell(f.humidity),
                        createCell(f.pressure),
                        createCell(f.wind),
                        createCell(seeingLabel),
                        createCell(transparencyLabel)
                    );
                    tbody.appendChild(tr);

                    // Alerta simples: céu limpo e seeing bom. Só o primeiro
                    // horário limpo (o mais próximo) é mostrado — sobrescrever
                    // no loop exibiria o último, menos útil para planear.
                    if (
                        !alertShown &&
                        f.clouds < 20 &&
                        (f.seeing_key === "seeing_good" || f.seeing === "Bom")
                    ) {
                        alertShown = true;
                        document.getElementById("weather-alerts").hidden = false;
                        document.getElementById("alert-text").textContent = t(
                            "weather_alert_clear",
                            { time: f.time }
                        );
                    }
                });
            })
            .catch(() => {
                // Falha de rede (servidor/local inacessível): o fetch rejeita
                // antes de haver JSON; sem catch o utilizador ficava sem feedback.
                loading.hidden = false;
                loading.textContent = `${t("generic_error")}: ${t("generic_error_comm")}`;
            });
    }

    select.addEventListener("change", loadWeather);
    document.addEventListener("DOMContentLoaded", loadWeather);
})();