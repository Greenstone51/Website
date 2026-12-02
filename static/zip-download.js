/* Shared browser-side polling for asynchronous ZIP downloads. */
(() => {
    const sleep = ms => new Promise(resolve => window.setTimeout(resolve, ms));
    window.zipDownloadActive = false;

    window.runZipDownload = async function ({endpoint, files, button, extraBody = {}, headers = {}, downloadName = "greenstone51_downloads.zip"}) {
        if (!Array.isArray(files) || files.length < 2 || window.zipDownloadActive) return;
        const panel = document.getElementById("zipProgressPanel");
        const message = document.getElementById("zipProgressMessage");
        const progress = document.getElementById("zipProgressBar");
        const percent = document.getElementById("zipProgressPercent");
        const cancelButton = document.getElementById("zipCancelButton");
        const checksum = document.getElementById("zipChecksum");
        let jobId = null;
        let pageHideHandler = null;

        const show = (text, value, showCancel = true) => {
            panel.style.display = "block";
            message.textContent = text;
            progress.value = Math.max(0, Math.min(100, Number(value) || 0));
            percent.textContent = Math.round(progress.value) + "%";
            cancelButton.style.display = showCancel ? "" : "none";
        };
        const cancelOnLeave = () => {
            if (!jobId) return;
            const url = endpoint + "/" + encodeURIComponent(jobId) + "/cancel";
            if (navigator.sendBeacon) {
                navigator.sendBeacon(url, new Blob([], {type: "application/json"}));
            } else {
                fetch(url, {method:"POST", credentials:"same-origin", keepalive:true}).catch(() => {});
            }
        };

        window.zipDownloadActive = true;
        button.disabled = true;
        if (checksum) { checksum.style.display = "none"; checksum.textContent = ""; }
        show("ZIP-Archiv wird vorbereitet …", 0, true);
        cancelButton.disabled = false;
        cancelButton.onclick = async () => {
            if (!jobId) return;
            cancelButton.disabled = true;
            show("Abbruch angefordert. Temporäre Daten werden entfernt …", progress.value, false);
            try {
                await fetch(endpoint + "/" + encodeURIComponent(jobId) + "/cancel", {
                    method:"POST", credentials:"same-origin", cache:"no-store"
                });
            } catch (error) {
                message.textContent = "Abbruch angefordert; der Server bereinigt den Job spätestens nach Ablauf der Aufbewahrungszeit.";
            }
        };

        try {
            const start = await fetch(endpoint, {
                method:"POST", credentials:"same-origin",
                headers:Object.assign({"Content-Type":"application/json"}, headers),
                body:JSON.stringify(Object.assign({files}, extraBody))
            });
            if (start.status === 401 || start.status === 403) {
                window.location.reload();
                return;
            }
            const started = await start.json().catch(() => ({}));
            if (!start.ok || !started.success || !started.job_id) {
                throw new Error(started.message || "ZIP-Erstellung konnte nicht gestartet werden.");
            }
            jobId = started.job_id;
            pageHideHandler = cancelOnLeave;
            window.addEventListener("pagehide", pageHideHandler);

            while (jobId) {
                await sleep(900);
                const response = await fetch(endpoint + "/" + encodeURIComponent(jobId) + "/status", {
                    method:"GET", credentials:"same-origin", cache:"no-store"
                });
                if (response.status === 401 || response.status === 403) {
                    window.location.reload();
                    return;
                }
                const state = await response.json().catch(() => ({}));
                if (!response.ok || !state.success) {
                    throw new Error(state.message || "ZIP-Status konnte nicht abgerufen werden.");
                }
                show(state.message || "ZIP-Archiv wird gepackt …", state.progress_percent || 0,
                    !["completed","failed","cancelled"].includes(state.state));
                if (state.state === "completed") {
                    if (!/^[a-f0-9]{64}$/i.test(state.sha256 || "")) {
                        throw new Error("Das ZIP-Archiv wurde erstellt, aber seine Prüfsumme konnte nicht verifiziert werden. Der Download wurde nicht gestartet.");
                    }
                    if (checksum) {
                        checksum.textContent = "SHA-256 des fertigen ZIP-Archivs: " + state.sha256;
                        checksum.style.display = "block";
                    }
                    const completedId = jobId;
                    jobId = null;
                    const link = document.createElement("a");
                    link.href = endpoint + "/" + encodeURIComponent(completedId) + "/file";
                    link.download = downloadName;
                    link.style.display = "none";
                    document.body.appendChild(link);
                    link.click();
                    link.remove();
                    show("ZIP-Archiv fertig. Der Download wurde gestartet.", 100, false);
                    return;
                }
                if (state.state === "cancelled") {
                    jobId = null;
                    show("ZIP-Erstellung wurde abgebrochen.", 0, false);
                    return;
                }
                if (state.state === "failed") {
                    throw new Error(state.message || "ZIP-Erstellung fehlgeschlagen.");
                }
            }
        } catch (error) {
            message.textContent = error && error.message ? error.message : "ZIP-Download fehlgeschlagen.";
            progress.value = 0;
            percent.textContent = "0%";
            cancelButton.style.display = "none";
        } finally {
            if (pageHideHandler) window.removeEventListener("pagehide", pageHideHandler);
            jobId = null;
            window.zipDownloadActive = false;
            if (typeof window.updateDownloadButton === "function") {
                window.updateDownloadButton();
            } else {
                button.disabled = false;
            }
            cancelButton.disabled = false;
        }
    };
})();
