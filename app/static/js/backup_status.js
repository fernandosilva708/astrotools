// SPDX-License-Identifier: GPL-2.0-only
// Polling do estado das tarefas de cópia/importação na página de backup
// (endpoint /backup/status.json, só administração). Antes desta página só
// reflectia o estado no carregamento: iniciar um backup exigia recarregar a
// página para ver o progresso. O cliente faz polling enquanto o separador
// está visível (pausa em separadores escondidos para não castigar o Pi) e
// actualiza os quatro cartões (rclone, Seestar USB, Seestar WiFi, base de
// dados) e o cartão do pipeline (contagens, espaço em disco, última sessão)
// com DOM seguro — apenas textContent, nunca innerHTML. As chamadas t()
// seguem o padrão de seestar_remote.js: i18n.js é carregado com defer antes
// deste script.
(function () {
    "use strict";

    const POLL_INTERVAL_MS = 5000;
    // O URL fica num atributo data do cartão de sincronização; sem ele o
    // módulo sai (página sem cartão, por exemplo num template antigo).
    const syncCard = document.getElementById("backup-sync-card");
    const statusUrl = syncCard ? syncCard.getAttribute("data-status-url") : null;
    if (!statusUrl) {
        return;
    }

    let timer = null;
    let inFlight = false;

    function setText(id, text) {
        const el = document.getElementById(id);
        if (el) {
            el.textContent = text;
        }
    }

    // Tradução defensiva: t() está sempre definido (i18n.js com defer), mas
    // os testes do harness podem carregá-lo sem stub completo.
    function translate(key, fallback) {
        if (typeof t === "function") {
            const value = t(key);
            if (value && value !== key) {
                return value;
            }
        }
        return fallback;
    }

    // Actualiza um cartão de tarefa: estado (texto traduzido), último
    // resultado, última execução e o botão (desactivado enquanto corre).
    function renderJob(prefix, job, runningKey, stoppedKey, runningFallback, stoppedFallback) {
        const running = Boolean(job && job.running);
        setText(
            prefix + "-status",
            running
                ? translate(runningKey, runningFallback)
                : translate(stoppedKey, stoppedFallback)
        );
        setText(prefix + "-result", job && job.last_result ? String(job.last_result) : "");
        setText(
            prefix + "-lastrun",
            job && job.last_run ? String(job.last_run) : translate("backup_never", "Nunca")
        );
        const btn = document.getElementById(prefix + "-btn");
        if (btn) {
            btn.disabled = running;
        }
    }

    // Linha da última sessão do pipeline: "estado · origem · data · N
    // ficheiros verificados" (o rótulo traduzido vem de backup_verified_files,
    // igual ao template). Sem sessões usa backup_session_none.
    function renderLastSession(session) {
        if (!session) {
            setText("backup-last-session", translate("backup_session_none", "Sem sessões registadas."));
            return;
        }
        const verified = translate("backup_verified_files", "ficheiros verificados");
        setText(
            "backup-last-session",
            session.status +
                " · " +
                session.triggered_by +
                " · " +
                session.started_at +
                " · " +
                session.verified_files +
                " " +
                verified
        );
    }

    function render(data) {
        renderJob(
            "backup-sync",
            data,
            "backup_running",
            "backup_stopped",
            "A sincronizar...",
            "Parado"
        );
        renderJob(
            "backup-usb",
            data.seestar_usb,
            "backup_seestar_running",
            "backup_seestar_stopped",
            "A transferir...",
            "Inativo"
        );
        renderJob(
            "backup-wifi",
            data.seestar_wifi,
            "backup_seestar_running",
            "backup_seestar_stopped",
            "A transferir...",
            "Inativo"
        );
        renderJob(
            "backup-db",
            data.database,
            "backup_db_running",
            "backup_db_stopped",
            "A copiar...",
            "Inactivo"
        );

        const counts = data.counts || {};
        setText("backup-count-pending", String(counts.pending || 0));
        setText("backup-count-uploaded", String(counts.uploaded || 0));
        setText("backup-count-purged", String(counts.purged || 0));

        const disk = data.disk_free_gb;
        setText(
            "backup-disk-free",
            disk === null || disk === undefined ? "—" : disk + " GB"
        );

        renderLastSession(data.last_session);
    }

    async function refresh() {
        // Evita sobreposição de pedidos quando a resposta demora mais que o
        // intervalo (o Pi pode estar ocupado com o próprio backup).
        if (inFlight) {
            return;
        }
        inFlight = true;
        try {
            const res = await fetch(statusUrl, {
                headers: { Accept: "application/json" },
            });
            if (!res.ok) {
                return;
            }
            render(await res.json());
        } catch (err) {
            // Falha de rede: mantém o último estado conhecido e tenta no
            // próximo ciclo (o separador visível volta a fazer polling).
        } finally {
            inFlight = false;
        }
    }

    function start() {
        if (timer === null) {
            refresh();
            timer = setInterval(refresh, POLL_INTERVAL_MS);
        }
    }

    function stop() {
        if (timer !== null) {
            clearInterval(timer);
            timer = null;
        }
    }

    // Pausa quando o separador fica escondido e retoma (com refresh imediato)
    // quando volta a ficar visível.
    document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "hidden") {
            stop();
        } else {
            start();
        }
    });

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();