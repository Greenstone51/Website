(() => {
    "use strict";
    const page = document.querySelector("[data-ops-page]");
    if (!page) return;
    const csrf = document.querySelector('meta[name="ops-csrf"]')?.content || "";
    const formatBytes = value => {
        if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
        const units = ["B", "KiB", "MiB", "GiB", "TiB"];
        let size = Number(value), unit = 0;
        while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit++; }
        return size.toFixed(unit ? 1 : 0) + " " + units[unit];
    };
    const formatRate = value => value === null || value === undefined ? "noch keine Messung" : formatBytes(value) + "/s";
    const formatUptime = value => {
        if (value === null || value === undefined) return "Nicht verfügbar";
        let seconds = Math.max(0, Math.floor(value));
        const days = Math.floor(seconds / 86400); seconds %= 86400;
        const hours = Math.floor(seconds / 3600); seconds %= 3600;
        const minutes = Math.floor(seconds / 60);
        return [days ? days + " T" : "", hours ? hours + " Std." : "", minutes + " Min."].filter(Boolean).join(" ");
    };
    const el = id => document.getElementById(id);
    const setText = (id, value) => { const node = el(id); if (node) node.textContent = value; };
    const meter = (id, value) => { const node = el(id); if (node) node.style.width = Math.max(0, Math.min(100, Number(value) || 0)) + "%"; };
    async function getJson(url, options = {}) {
        const response = await fetch(url, Object.assign({credentials:"same-origin",cache:"no-store"}, options));
        const payload = await response.json().catch(() => ({}));
        if (response.status === 401) { window.location.href = "/ops/login"; throw new Error("Sitzung abgelaufen."); }
        if (!response.ok || payload.success === false) throw new Error(payload.message || ("HTTP " + response.status));
        return payload;
    }

    function renderSystem(metrics) {
        setText("cpuValue", metrics.cpu_percent === null ? "Nicht verfügbar" : metrics.cpu_percent.toFixed(1) + " %");
        meter("cpuBar", metrics.cpu_percent);
        setText("loadValue", metrics.load_average ? "Load Average: " + metrics.load_average.join(" / ") : "Load Average: nicht verfügbar");
        const memory = metrics.memory || {};
        setText("memoryValue", memory.available ? memory.used_percent.toFixed(1) + " %" : "Nicht verfügbar");
        meter("memoryBar", memory.used_percent);
        setText("memoryDetails", memory.available
            ? formatBytes(memory.used_bytes) + " belegt von " + formatBytes(memory.total_bytes) + " · " + formatBytes(memory.available_bytes) + " verfügbar"
            : "RAM-Daten aus /proc/meminfo nicht verfügbar");
        setText("uptimeValue", formatUptime(metrics.uptime_seconds));
        setText("hostValue", "Host: " + (metrics.hostname || "unbekannt"));

        const filesystems = el("filesystemList"); filesystems.replaceChildren();
        if (!metrics.filesystems?.length) {
            const empty = document.createElement("p"); empty.className = "ops-empty"; empty.textContent = "Keine lesbaren Dateisysteme gefunden."; filesystems.append(empty);
        } else {
            for (const fs of metrics.filesystems) {
                const row = document.createElement("article"); row.className = "ops-data-row";
                const top = document.createElement("div"); top.className = "ops-data-row-top";
                const name = document.createElement("strong"); name.textContent = fs.mountpoint;
                const percent = document.createElement("strong"); percent.textContent = fs.used_percent.toFixed(1) + " %";
                top.append(name, percent);
                const bar = document.createElement("div"); bar.className = "ops-meter";
                const fill = document.createElement("span"); fill.style.width = Math.max(0, Math.min(100, fs.used_percent)) + "%"; bar.append(fill);
                const meta = document.createElement("div"); meta.className = "ops-data-meta";
                [fs.device, fs.filesystem, formatBytes(fs.used_bytes) + " / " + formatBytes(fs.total_bytes) + " belegt", formatBytes(fs.free_bytes) + " frei"].forEach(value => {
                    const item = document.createElement("span"); item.textContent = value; meta.append(item);
                });
                row.append(top, bar, meta); filesystems.append(row);
            }
        }

        const io = el("diskIoList"); io.replaceChildren();
        if (!metrics.disk_io?.length) {
            const empty = document.createElement("p"); empty.className = "ops-empty"; empty.textContent = "Keine Blockgeräte bzw. keine I/O-Daten verfügbar."; io.append(empty);
        } else {
            for (const disk of metrics.disk_io) {
                const row = document.createElement("article"); row.className = "ops-data-row";
                const top = document.createElement("div"); top.className = "ops-data-row-top";
                const name = document.createElement("strong"); name.textContent = disk.device;
                const rate = document.createElement("span"); rate.textContent = "Lesen " + formatRate(disk.read_bytes_per_second) + " · Schreiben " + formatRate(disk.write_bytes_per_second);
                top.append(name, rate); row.append(top); io.append(row);
            }
        }

        const temps = el("temperatureList"); temps.replaceChildren();
        if (!metrics.temperatures?.length) {
            const empty = document.createElement("p"); empty.className = "ops-empty";
            empty.textContent = "Keine lesbaren Temperatur-Sensoren gefunden. Das ist auf Systemen ohne freigegebene Thermal-Zones/hwmon-Sensoren normal.";
            temps.append(empty);
        } else {
            for (const sensor of metrics.temperatures) {
                const row = document.createElement("article"); row.className = "ops-data-row ops-data-row-top";
                const name = document.createElement("strong"); name.textContent = sensor.sensor;
                const value = document.createElement("span"); value.textContent = sensor.celsius.toFixed(1) + " °C";
                row.append(name, value); temps.append(row);
            }
        }
        setText("systemSummary", (metrics.hostname || "Linux-Host") + " · Uptime " + formatUptime(metrics.uptime_seconds));
        setText("systemUpdated", "Zuletzt aktualisiert: " + new Date(metrics.timestamp * 1000).toLocaleString("de-DE"));
    }

    async function refreshSystem() {
        if (document.hidden) return;
        try { const payload = await getJson("/ops/api/system"); renderSystem(payload.metrics); setText("systemFeedback", ""); }
        catch (error) { setText("systemFeedback", error.message || "Systemdaten konnten nicht geladen werden."); }
    }

    function renderGameservers(servers, configured, message) {
        const list = el("gameserverList"); list.replaceChildren();
        if (!configured || !servers?.length) {
            const empty = document.createElement("div"); empty.className = "ops-empty";
            empty.textContent = message || "Keine Gameserver konfiguriert. Siehe docs/server-dashboard-setup.md.";
            list.append(empty); return;
        }
        for (const server of servers) {
            const card = document.createElement("article"); card.className = "card ops-game-card";
            const heading = document.createElement("div"); heading.className = "ops-game-heading";
            const info = document.createElement("div");
            const name = document.createElement("h2"); name.textContent = server.name;
            const unit = document.createElement("p"); unit.className = "ops-game-unit"; unit.textContent = server.unit;
            const description = document.createElement("p"); description.className = "ops-muted"; description.textContent = server.description || "";
            info.append(name, unit, description);
            const state = document.createElement("span"); state.className = "ops-state " + (server.active_state || "unknown");
            state.textContent = server.error || ((server.active_state || "unknown") + " / " + (server.sub_state || "unknown"));
            heading.append(info, state); card.append(heading);
            if (server.active_since) { const since = document.createElement("p"); since.className = "ops-muted"; since.textContent = "Aktiv seit: " + server.active_since; card.append(since); }
            const actions = document.createElement("div"); actions.className = "ops-game-actions";
            [["start","Start"],["stop","Stop"],["restart","Restart"]].forEach(([action,label]) => {
                const button = document.createElement("button"); button.type = "button"; button.className = "btn-action btn-outline"; button.textContent = label;
                button.addEventListener("click", () => runGameAction(server.id, action)); actions.append(button);
            });
            const logs = document.createElement("button"); logs.type = "button"; logs.className = "btn-action"; logs.textContent = "Logs anzeigen";
            logs.addEventListener("click", () => loadLogs(server.id, server.unit)); actions.append(logs);
            card.append(actions); list.append(card);
        }
    }

    async function refreshGameservers() {
        try { const payload = await getJson("/ops/api/gameservers"); renderGameservers(payload.servers, payload.configured, payload.message); setText("gameserverFeedback", ""); }
        catch (error) { setText("gameserverFeedback", error.message || "Gameserver konnten nicht geladen werden."); }
    }

    async function runGameAction(serverId, action) {
        const prompt = action === "stop" ? "Diesen Gameserver wirklich stoppen?" : action === "restart" ? "Diesen Gameserver wirklich neu starten?" : "Diesen Gameserver starten?";
        if (!window.confirm(prompt)) return;
        try {
            const payload = await getJson("/ops/api/gameservers/" + encodeURIComponent(serverId) + "/" + action, {
                method:"POST",headers:{"X-CSRF-Token":csrf}
            });
            setText("gameserverFeedback", payload.message || "Aktion übergeben."); await refreshGameservers();
        } catch (error) { setText("gameserverFeedback", error.message || "Aktion fehlgeschlagen."); }
    }

    async function loadLogs(serverId, unit) {
        setText("logTarget", unit); setText("gameserverLogs", "Logs werden geladen …");
        try {
            const payload = await getJson("/ops/api/gameservers/" + encodeURIComponent(serverId) + "/logs");
            setText("gameserverLogs", payload.logs || "(Keine Logeinträge vorhanden.)");
        } catch (error) { setText("gameserverLogs", error.message || "Logs konnten nicht geladen werden."); }
    }

    if (page.dataset.opsPage === "system") {
        el("refreshSystem")?.addEventListener("click", refreshSystem); refreshSystem(); window.setInterval(refreshSystem, 10000);
    }
    if (page.dataset.opsPage === "gameservers") {
        el("refreshGameservers")?.addEventListener("click", refreshGameservers); refreshGameservers(); window.setInterval(refreshGameservers, 12000);
    }
})();
