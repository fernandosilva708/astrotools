// SPDX-License-Identifier: GPL-2.0-only
// Planeador de sessão (R2-2: movido do <script> interno).
// Gráfico de altitude por objeto (Chart.js via CDN) e fecho do modal.
(function () {
    "use strict";

    const modal = document.getElementById("chartModal");
    if (!modal) {
        return;
    }

    let myChart = null;

    async function showChart(objName, btn) {
        const title = document.getElementById("chartTitle");
        title.innerText = `${typeof t === "function" ? t("planner_altitude_chart") : "Altitude"}: ${objName}`;
        modal.showModal();

        // Instante pesquisado (quando o índice foi pesquisado por data/hora):
        // a janela do gráfico começa aí, coerente com a lista de objetos.
        const startDate = btn ? btn.getAttribute("data-start-date") : null;
        const startTime = btn ? btn.getAttribute("data-start-hora") : null;
        let url = `/planner/chart/${encodeURIComponent(objName)}`;
        if (startDate && startTime) {
            url += `?data=${encodeURIComponent(startDate)}&hora=${encodeURIComponent(startTime)}`;
        }

        const ctx = document.getElementById("altitudeChart").getContext("2d");
        try {
            const response = await fetch(url);
            const data = await response.json();
            if (!response.ok || !Array.isArray(data.labels)) {
                // Erro do servidor (ex.: objeto não encontrado): mostra a
                // mensagem devolvida em vez de rebentar com data.labels.
                throw new Error(data.error || response.status);
            }
            renderChart(ctx, data, objName);
        } catch (err) {
            title.innerText = `${t("planner_chart_error")}: ${objName}`;
            if (myChart) {
                myChart.destroy();
                myChart = null;
            }
        }
    }

    function renderChart(ctx, data, objName) {
        if (myChart) {
            myChart.destroy();
        }

        // Cores de texto/grelha conforme o tema activo (R2-8): os predefinidos
        // do Chart.js (cinzenta escura) teriam baixo contraste no cartão escuro.
        const dark = document.documentElement.getAttribute("data-theme") === "dark";
        const textColor = dark ? "#e7eaf0" : "#373a47";
        const gridColor = dark ? "rgba(231, 234, 240, 0.14)" : "rgba(55, 58, 71, 0.14)";

        const datasets = [
            {
                label: t("planner_chart_altitude"),
                data: data.altitudes,
                borderColor: "#007bff",
                backgroundColor: "rgba(0, 123, 255, 0.1)",
                fill: true,
                tension: 0.4,
            },
        ];
        // Série opcional da Lua (o servidor só a inclui quando as efemérides
        // da Lua estão disponíveis): mostra quando ela está acima do
        // horizonte durante a janela do alvo.
        if (Array.isArray(data.moon_altitudes)) {
            datasets.push({
                label: t("planner_chart_moon"),
                data: data.moon_altitudes,
                borderColor: "#f0ad4e",
                backgroundColor: "rgba(240, 173, 78, 0.1)",
                fill: false,
                tension: 0.4,
            });
        }
        // Série opcional da masa de aire (eixo à direita, escala própria):
        // qualidade óptica ao longo da noite — 1,00 na vertical, ~38 no
        // horizonte. Abaixo do horizonte o servidor devolve null e o
        // Chart.js desenha um intervalo em falta.
        const hasAirmass = Array.isArray(data.airmasses);
        if (hasAirmass) {
            datasets.push({
                label: t("planner_chart_airmass"),
                data: data.airmasses,
                borderColor: "#20c997",
                backgroundColor: "rgba(32, 201, 151, 0.1)",
                fill: false,
                tension: 0.4,
                yAxisID: "y1",
            });
        }

        const scales = {
            x: {
                ticks: { color: textColor },
                grid: { color: gridColor },
                title: { display: true, text: t("eph_time"), color: textColor },
            },
            y: {
                beginAtZero: true,
                max: 90,
                ticks: { color: textColor },
                grid: { color: gridColor },
                title: { display: true, text: t("planner_chart_degrees"), color: textColor },
            },
        };
        if (hasAirmass) {
            // Eixo da masa de aire à direita, sem grelha própria para não
            // poluir o gráfico (a grelha principal é a da altitude).
            scales.y1 = {
                position: "right",
                beginAtZero: true,
                ticks: { color: textColor },
                grid: { drawOnChartArea: false },
                title: { display: true, text: t("planner_chart_airmass"), color: textColor },
            };
        }

        myChart = new Chart(ctx, {
            type: "line",
            data: {
                labels: data.labels,
                datasets: datasets,
            },
            options: {
                scales: scales,
            },
        });
    }

    document.addEventListener("DOMContentLoaded", () => {
        document.querySelectorAll(".btn-chart").forEach((btn) => {
            btn.addEventListener("click", function (e) {
                e.preventDefault();
                showChart(this.getAttribute("data-object"), this);
            });
        });

        // Fecho do modal de forma acessível (substitui onclick inline).
        const closeBtn = modal.querySelector("a.close");
        if (closeBtn) {
            closeBtn.addEventListener("click", function (e) {
                e.preventDefault();
                modal.close();
            });
        }
    });
})();