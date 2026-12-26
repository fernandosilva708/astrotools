// SPDX-License-Identifier: GPL-2.0-only
// Listagem dos snapshots da base de dados guardados no remoto (cartão
// "Cópia da Base de Dados" da página /backup). O botão "Ver Snapshots
// Remotos" consulta /backup/database/snapshots.json (só administração) e
// apresenta os pontos de recuperação disponíveis — nome, tamanho e data —
// com DOM seguro (createElement/textContent, nunca innerHTML). A política
// de retenção (DB_BACKUP_KEEP) é resumida no estado acima da lista.
(function () {
    "use strict";

    const btn = document.getElementById("backup-db-snapshots-btn");
    if (!btn) {
        return;
    }
    const statusEl = document.getElementById("backup-db-snapshots-status");
    const listEl = document.getElementById("backup-db-snapshots-list");
    const url = btn.getAttribute("data-snapshots-url");
    if (!statusEl || !listEl || !url) {
        return;
    }

    let inFlight = false;

    // Tradução defensiva: t() vem de i18n.js (carregado com defer antes).
    function translate(key, fallback, vars) {
        if (typeof t === "function") {
            const value = vars ? t(key, vars) : t(key);
            if (value && value !== key) {
                return value;
            }
        }
        return fallback;
    }

    // Tamanho legível: bytes → KB/MB/GB com uma casa decimal.
    function formatSize(bytes) {
        if (typeof bytes !== "number" || !isFinite(bytes) || bytes < 0) {
            return "—";
        }
        if (bytes < 1024) {
            return bytes + " B";
        }
        const units = ["KB", "MB", "GB", "TB"];
        let value = bytes;
        let unit = -1;
        do {
            value /= 1024;
            unit += 1;
        } while (value >= 1024 && unit < units.length - 1);
        return value.toFixed(1) + " " + units[unit];
    }

    function clearList() {
        while (listEl.firstChild) {
            listEl.removeChild(listEl.firstChild);
        }
    }

    // Linha da lista: nome · tamanho · data de modificação.
    function addSnapshotRow(snapshot) {
        const li = document.createElement("li");
        const name = document.createElement("strong");
        name.textContent = String(snapshot.name || "");
        li.appendChild(name);
        const details = document.createElement("small");
        const size = formatSize(snapshot.size);
        const modified = snapshot.modified ? " · " + snapshot.modified : "";
        details.textContent = size + modified;
        li.appendChild(document.createTextNode(" "));
        li.appendChild(details);
        listEl.appendChild(li);
    }

    function renderSummary(count, keep) {
        if (keep === 0) {
            statusEl.textContent = translate(
                "backup_db_snapshots_retention_off",
                "Retenção desligada — " + count + " snapshot(s) no remoto.",
                { count: count }
            );
            return;
        }
        statusEl.textContent = translate(
            "backup_db_snapshots_summary",
            count + " snapshot(s) no remoto · retenção: manter os mais recentes " + keep + ".",
            { count: count, keep: keep }
        );
    }

    async function load() {
        if (inFlight) {
            return;
        }
        inFlight = true;
        btn.disabled = true;
        statusEl.textContent = translate(
            "backup_db_snapshots_loading",
            "A listar snapshots no remoto..."
        );
        try {
            const res = await fetch(url, { headers: { Accept: "application/json" } });
            let payload = {};
            try {
                payload = await res.json();
            } catch (parseErr) {
                payload = {};
            }
            if (!res.ok) {
                // Erro traduzível (error_key) com fallback PT da resposta.
                const key = payload && payload.error_key ? String(payload.error_key) : "";
                const fallback =
                    payload && payload.error
                        ? String(payload.error)
                        : translate(
                              "backup_db_snapshots_error",
                              "Falha ao listar os snapshots remotos."
                          );
                statusEl.textContent = key ? translate(key, fallback) : fallback;
                clearList();
                return;
            }
            const snapshots = Array.isArray(payload.snapshots) ? payload.snapshots : [];
            const keep = typeof payload.keep === "number" ? payload.keep : 0;
            clearList();
            if (snapshots.length === 0) {
                statusEl.textContent = translate(
                    "backup_db_snapshots_empty",
                    "Sem snapshots no remoto."
                );
                return;
            }
            renderSummary(snapshots.length, keep);
            snapshots.forEach(addSnapshotRow);
        } catch (err) {
            // Falha de rede: mensagem traduzível, sem rebentar.
            statusEl.textContent = translate(
                "backup_db_snapshots_error",
                "Falha ao listar os snapshots remotos."
            );
            clearList();
        } finally {
            inFlight = false;
            btn.disabled = false;
        }
    }

    btn.addEventListener("click", load);
})();