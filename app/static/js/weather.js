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

                data.forecast.forEach((f) => {
                    const tr = document.createElement("tr");
                    const cloudsCell = document.createElement("td");
                    const progress = document.createElement("progress");
                    progress.value = f.clouds;
                    progress.max = 100;
                    cloudsCell.append(progress, document.createTextNode(` ${f.clouds}%`));
                    tr.append(
                        createCell(f.time),
                        cloudsCell,
                        createCell(f.temp),
                        createCell(f.dew_point),
                        createCell(f.humidity),
                        createCell(f.pressure),
                        createCell(f.wind),
                        createCell(f.seeing),
                        createCell(f.transparency)
                    );
                    tbody.appendChild(tr);

                    // Alerta simples: céu limpo e seeing bom
                    if (f.clouds < 20 && f.seeing === "Bom") {
                        document.getElementById("weather-alerts").hidden = false;
                        document.getElementById("alert-text").textContent = t(
                            "weather_alert_clear",
                            { time: f.time }
                        );
                    }
                });
            });
    }

    select.addEventListener("change", loadWeather);
    document.addEventListener("DOMContentLoaded", loadWeather);
})();