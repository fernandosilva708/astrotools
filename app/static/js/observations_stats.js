// SPDX-License-Identifier: GPL-2.0-only
// Página de estatísticas do diário (/observations/stats): desenha o gráfico
// mensal (últimos 12 meses) e o gráfico dos alvos mais observados a partir
// de /observations/stats.json, usando Chart.js (CDN já permitido na CSP).
// Sem dados o parágrafo "stats_no_data" fica visível e os gráficos ficam
// escondidos; sem Chart.js (CDN bloqueado) mostra-se um aviso traduzível.
(function () {
    "use strict";

    const noDataEl = document.getElementById("statsNoData");
    const chartsEl = document.getElementById("statsCharts");
    const monthlyCanvas = document.getElementById("monthlyChart");
    const targetsCanvas = document.getElementById("topTargetsChart");
    if (!noDataEl || !chartsEl || !monthlyCanvas || !targetsCanvas) {
        return;
    }

    // Tradução defensiva: t() vem de i18n.js (carregado com defer antes).
    function translate(key, fallback) {
        if (typeof t === "function") {
            const value = t(key);
            if (value && value !== key) {
                return value;
            }
        }
        return fallback;
    }

    // Cor única legível nos dois temas (azul semitransparente).
    const BAR_COLOR = "rgba(99, 179, 237, 0.7)";
    const BAR_BORDER = "rgba(99, 179, 237, 1)";

    function baseOptions(yTitle) {
        return {
            responsive: true,
            plugins: {
                legend: { display: false },
                title: { display: false },
            },
            scales: {
                y: {
                    beginAtZero: true,
                    ticks: { precision: 0 },
                    title: { display: true, text: yTitle },
                },
            },
        };
    }

    function renderCharts(stats) {
        const monthly = Array.isArray(stats.monthly) ? stats.monthly : [];
        const topTargets = Array.isArray(stats.topTargets) ? stats.topTargets : [];

        new Chart(monthlyCanvas, {
            type: "bar",
            data: {
                labels: monthly.map(function (entry) {
                    return entry && entry.key ? String(entry.key) : "";
                }),
                datasets: [
                    {
                        label: translate("stats_total_observations", "Observações"),
                        data: monthly.map(function (entry) {
                            return entry && typeof entry.count === "number" ? entry.count : 0;
                        }),
                        backgroundColor: BAR_COLOR,
                        borderColor: BAR_BORDER,
                        borderWidth: 1,
                    },
                ],
            },
            options: baseOptions(translate("stats_observations_unit", "Observações")),
        });

        new Chart(targetsCanvas, {
            type: "bar",
            data: {
                labels: topTargets.map(function (entry) {
                    return entry && entry.target ? String(entry.target) : "";
                }),
                datasets: [
                    {
                        label: translate("stats_total_observations", "Observações"),
                        data: topTargets.map(function (entry) {
                            return entry && typeof entry.count === "number" ? entry.count : 0;
                        }),
                        backgroundColor: BAR_COLOR,
                        borderColor: BAR_BORDER,
                        borderWidth: 1,
                    },
                ],
            },
            options: (function () {
                const options = baseOptions(translate("stats_observations_unit", "Observações"));
                // Alvos mais observados: barras horizontais (rótulos longos).
                options.indexAxis = "y";
                return options;
            })(),
        });
    }

    async function load() {
        try {
            const response = await fetch("/observations/stats.json", {
                headers: { Accept: "application/json" },
            });
            if (!response.ok) {
                throw new Error("stats.json HTTP " + response.status);
            }
            const stats = await response.json();
            const total = typeof stats.total_observations === "number" ? stats.total_observations : 0;
            if (total === 0) {
                // Sem observações: mantém-se a mensagem "stats_no_data".
                return;
            }
            if (typeof Chart === "undefined") {
                // Chart.js indisponível (CDN bloqueado): aviso traduzível.
                noDataEl.textContent = translate(
                    "stats_charts_unavailable",
                    "Os gráficos exigem a biblioteca Chart.js, que não foi carregada."
                );
                return;
            }
            noDataEl.hidden = true;
            chartsEl.hidden = false;
            renderCharts(stats);
        } catch (err) {
            // Falha de rede ou resposta inválida: mantém o texto por defeito
            // do parágrafo (já visível), sem rebentar a página.
        }
    }

    load();
})();