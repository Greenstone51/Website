(() => {
    "use strict";
    const page = document.querySelector("[data-public-system-page]");
    if (!page) return;
    const REFRESH_INTERVAL_MS = 15000;

    const el = id => document.getElementById(id);
    const setText = (id, value) => { const node = el(id); if (node) node.textContent = value; };
    const num = value => (value === null || value === undefined || !Number.isFinite(Number(value))) ? null : Number(value);
    const meter = (id, value) => {
        const node = el(id);
        if (!node) return;
        const percent = num(value);
        node.style.width = (percent === null ? 0 : Math.max(0, Math.min(100, percent))) + "%";
    };
    const percentText = value => { const number = num(value); return number === null ? "Nicht verfügbar" : number.toFixed(1) + " %"; };
    const formatUptime = value => {
        const seconds = num(value);
        if (seconds === null) return "Nicht verfügbar";
        const total = Math.max(0, Math.floor(seconds));
        const days = Math.floor(total / 86400);
        const hours = Math.floor((total % 86400) / 3600);
        const minutes = Math.floor((total % 3600) / 60);
        return [days ? days + " T" : "", hours ? hours + " Std." : "", minutes + " Min."].filter(Boolean).join(" ") || "0 Min.";
    };

    function render(metrics) {
        setText("publicCpuValue", percentText(metrics.cpu_percent));
        meter("publicCpuBar", metrics.cpu_percent);
        setText("publicLoadValue", Array.isArray(metrics.load_average) && metrics.load_average.length
            ? "Load Average: " + metrics.load_average.join(" / ")
            : "Load Average: nicht verfügbar");
        setText("publicMemoryValue", percentText(metrics.memory_percent));
        meter("publicMemoryBar", metrics.memory_percent);
        setText("publicDiskValue", percentText(metrics.disk_percent));
        meter("publicDiskBar", metrics.disk_percent);
        setText("publicUptimeValue", "Uptime: " + formatUptime(metrics.uptime_seconds));
        setText("publicSummary", "CPU, Speicher und Auslastung des Hosts");
        setText("publicUpdated", "Zuletzt aktualisiert: " + new Date().toLocaleString("de-DE"));
    }

    async function refresh() {
        if (document.hidden) return;
        try {
            const response = await fetch("/system/metrics", {credentials: "same-origin", cache: "no-store"});
            const payload = await response.json().catch(() => ({}));
            if (!response.ok || payload.success === false) throw new Error(payload.message || ("HTTP " + response.status));
            render(payload.metrics || {});
            setText("publicFeedback", "");
        } catch (error) {
            setText("publicFeedback", error.message || "Systemdaten konnten nicht geladen werden.");
        }
    }

    el("refreshPublicSystem")?.addEventListener("click", refresh);
    refresh();
    window.setInterval(refresh, REFRESH_INTERVAL_MS);
})();
