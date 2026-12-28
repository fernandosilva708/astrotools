// SPDX-License-Identifier: GPL-2.0-only
// Página de efemérides (R2-2: movido do <script> interno).
// Os endpoints são lidos de data-calculate-url/data-update-url (evita
// blocos <script> inline com interpolação Jinja).
(function () {
    "use strict";

    const form = document.getElementById("ephemerisForm");
    if (!form) {
        return;
    }

    const dateInput = document.getElementById("date");
    if (dateInput) {
        dateInput.valueAsDate = new Date();
    }

    // Hora opcional predefinida com a hora local actual (HH:MM): o cálculo por
    // defeito passa a ser "agora" em vez de 00:00 UTC.
    const timeInput = document.getElementById("time");
    if (timeInput) {
        const now = new Date();
        const pad = (n) => String(n).padStart(2, "0");
        timeInput.value = `${pad(now.getHours())}:${pad(now.getMinutes())}`;
    }

    function getCsrfToken() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute("content") : "";
    }

    // Atualização dos dados .bsp (apenas administradores; botão opcional).
    const updateBtn = document.getElementById("btn-update-bsp");
    if (updateBtn) {
        updateBtn.addEventListener("click", async function () {
            updateBtn.disabled = true;
            try {
                const res = await fetch(updateBtn.getAttribute("data-update-url"), {
                    method: "POST",
                    headers: { "X-CSRFToken": getCsrfToken() },
                });
                const data = await res.json();
                alert(data.message);
            } catch (e) {
                alert(t("eph_update_error"));
            } finally {
                updateBtn.disabled = false;
            }
        });
    }

    form.addEventListener("submit", async (e) => {
        e.preventDefault();
        // Data+hora: com hora, combina no fuso local do browser e converte para
        // UTC ISO ("AAAA-MM-DDTHH:MM+00:00") — sem hora, envia só a data e o
        // servidor assume 00:00 UTC (comportamento anterior).
        const dateValue = document.getElementById("date").value;
        let datePayload = dateValue;
        const timeValue = timeInput ? timeInput.value : "";
        if (dateValue && timeValue) {
            const local = new Date(`${dateValue}T${timeValue}`);
            if (!isNaN(local.getTime())) {
                datePayload = local.toISOString().slice(0, 16) + "+00:00";
            }
        }
        const body = {
            target: document.getElementById("target").value,
            lat: parseFloat(document.getElementById("lat").value) || 0,
            lon: parseFloat(document.getElementById("lon").value) || 0,
            elevation: parseFloat(document.getElementById("elevation").value) || 0,
            date: datePayload,
        };

        const resultsDiv = document.getElementById("results");
        const showNoEphemeris = () => {
            const p = document.createElement("p");
            p.className = "alert alert-warning";
            p.setAttribute("data-i18n", "eph_no_ephemeris");
            p.textContent = typeof t === "function" ? t("eph_no_ephemeris") : "Sem efemérides.";
            resultsDiv.replaceChildren(p);
        };

        // Erro específico do servidor (data inválida, objeto não suportado,
        // erro interno). Construído com textContent (DOM seguro); a mensagem
        // já vem traduzida pelo motor t() a partir do error_key.
        const showError = (message) => {
            const p = document.createElement("p");
            p.className = "alert alert-danger";
            p.textContent = message;
            resultsDiv.replaceChildren(p);
        };

        const appendRow = (tbody, label, value) => {
            const tr = document.createElement("tr");
            const labelCell = document.createElement("td");
            const strong = document.createElement("strong");
            strong.textContent = label;
            labelCell.appendChild(strong);
            const valueCell = document.createElement("td");
            valueCell.textContent = value == null ? "—" : String(value);
            tr.append(labelCell, valueCell);
            tbody.appendChild(tr);
        };

        try {
            const res = await fetch(form.getAttribute("data-calculate-url"), {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": getCsrfToken(),
                },
                body: JSON.stringify(body),
            });
            const data = await res.json();
            if (res.status === 200 && data.status === "success") {
                const table = document.createElement("table");
                table.className = "striped";
                const tbody = document.createElement("tbody");
                appendRow(tbody, t("eph_target"), data.target ? String(data.target).toUpperCase() : "—");
                appendRow(tbody, t("obs_ra"), data.ra);
                appendRow(tbody, t("obs_dec"), data.dec);
                appendRow(tbody, t("eph_elevation"), data.alt);
                appendRow(tbody, t("eph_azimuth"), data.az);
                // Masa de aire: espessura óptica da atmosfera ao longo da
                // linha de visão (1,00 na vertical; ~38 no horizonte).
                // Omitida quando o alvo está abaixo do horizonte.
                if (data.airmass) {
                    appendRow(tbody, t("eph_airmass"), data.airmass);
                }
                // Estrelas fixas/DSOs não têm distância física: o servidor omite
                // o campo e a linha fica de fora da tabela.
                if (data.distance) {
                    appendRow(tbody, t("eph_distance"), data.distance);
                }
                // Posição da Lua no mesmo instantâneo (contaminação do céu):
                // omitida quando não há kernel DE440 ou o cálculo falhou.
                if (data.moon_alt) {
                    appendRow(tbody, t("eph_moon_altitude"), data.moon_alt);
                    appendRow(tbody, t("eph_moon_azimuth"), data.moon_az);
                }
                // Nascer/pôr da Lua nas 24 h seguintes: cada linha só aparece
                // quando o servidor devolveu o cruzamento (pode faltar um para
                // a Lua circumpolar); omite-se sem kernel DE440.
                if (data.moon_rise) {
                    appendRow(tbody, t("eph_moon_rise"), data.moon_rise);
                }
                if (data.moon_set) {
                    appendRow(tbody, t("eph_moon_set"), data.moon_set);
                }
                // Culminação (transito): melhor instante nas próximas 24 h.
                // Omitida para satélites ou quando o cálculo falhou.
                if (data.transit_time) {
                    appendRow(tbody, t("eph_transit_time"), data.transit_time);
                    appendRow(tbody, t("eph_transit_altitude"), data.transit_alt);
                    // Masa de aire no melhor instante (culminação).
                    if (data.transit_airmass) {
                        appendRow(tbody, t("eph_transit_airmass"), data.transit_airmass);
                    }
                }
                // Nascer/pôr do alvo nas 24 h seguintes: cada linha só
                // aparece quando o servidor devolveu o cruzamento (pode
                // faltar um para corpos circumpolares).
                if (data.rise) {
                    appendRow(tbody, t("eph_rise"), data.rise);
                }
                if (data.set) {
                    appendRow(tbody, t("eph_set"), data.set);
                }
                // Fase e iluminação da Lua quando o alvo é a própria Lua: o
                // nome da fase traduz-se pela chave i18n com o rótulo PT como
                // fallback (t(key, fallback)). Sem kernel não é necessária —
                // é cálculo puro do ciclo sinódico.
                if (data.moon_phase) {
                    const phaseLabel = data.moon_phase_key
                        ? t(data.moon_phase_key, data.moon_phase)
                        : data.moon_phase;
                    appendRow(tbody, t("eph_moon_phase"), phaseLabel);
                    appendRow(tbody, t("eph_moon_illumination"), data.moon_illumination);
                    appendRow(
                        tbody,
                        t("eph_moon_age"),
                        `${data.moon_age} ${t("obs_moon_days_unit")}`
                    );
                }
                // Estado do céu no instante calculado (altitude do Sol): dia,
                // crepúsculo civil/náutico/astronómico ou noite astronómica.
                // O estado traduz-se pela chave i18n com o rótulo PT como
                // fallback (t(key, fallback)); omitido sem kernel DE440 ou
                // para satélites (sem observador topocêntrico).
                if (data.sky_key) {
                    appendRow(tbody, t("eph_sky_state"), t(data.sky_key, data.sky_label));
                    appendRow(tbody, t("eph_sun_altitude"), data.sky_alt);
                }
                table.appendChild(tbody);
                resultsDiv.replaceChildren(table);
            } else if (data.error_key && typeof t === "function") {
                // Erro fixo com chave: mostra a mensagem traduzida específica
                // (ex.: formato de data inválido) em vez do aviso genérico.
                showError(t(data.error_key));
            } else {
                // Sem error_key (ex.: kernel indisponível, mensagem dinâmica):
                // mantém-se o aviso genérico "sem efemérides".
                showNoEphemeris();
            }
        } catch (err) {
            showNoEphemeris();
        }
    });
})();