document.addEventListener("DOMContentLoaded", () => {
    const bootstrap = document.querySelector("[data-steam-bootstrap]");
    if (!bootstrap) return;

    const panel = document.querySelector("[data-steam-panel]");
    const manual = document.querySelector("[data-steam-manual]");
    const settings = document.querySelector("[data-steam-settings]");
    const fragment = document.querySelector("[data-steam-fragment]");
    const syncButton = document.querySelector("[data-steam-sync-now]");
    const toggleButton = document.querySelector("[data-steam-toggle]");
    const feedback = document.querySelector("[data-steam-message]");
    const dialog = document.querySelector("[data-steam-disconnect-dialog]");
    let state = panel ? JSON.parse(document.getElementById("steam-sync-state").textContent) : null;
    let serverTime = state?.server_time_ms ?? null;
    let receivedAt = performance.now();
    const initialConnection = state?.connection_id;
    let loginCheck = bootstrap.hasAttribute("data-login");
    let initialCheck = bootstrap.hasAttribute("data-initial");
    let enrichmentPending = bootstrap.hasAttribute("data-enrich");
    let enriching = false;
    let busy = false;
    let updatingSettings = false;
    let syncNeedsVerification = false;
    let message = "";
    let autoTimer, retryTimer, statusTimer;
    let nextCheck = 0;
    let polls = 0;
    let refreshVersion = 0;

    const dateFormat = new Intl.DateTimeFormat("en", {dateStyle: "medium", timeStyle: "short"});
    const timestamp = value => Date.parse(value) || 0;
    const now = () => serverTime === null ? Date.now() : serverTime + performance.now() - receivedAt;
    const isActive = () => document.visibilityState === "visible" && document.hasFocus();
    const wait = deadline => Math.max(0, Math.min(2147483647, deadline - now()));
    const headers = {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"};

    function updateText(selector, text) {
        const element = document.querySelector(selector);
        if (element && element.textContent.trim() !== text) element.textContent = text;
    }

    function formatDuration(seconds) {
        const parts = [];
        for (const [size, unit] of [[3600, "hour"], [60, "minute"], [1, "second"]]) {
            const count = Math.floor(seconds / size);
            if (count) parts.push(`${count} ${unit}${count === 1 ? "" : "s"}`);
            seconds %= size;
        }
        return parts.join(" ");
    }

    function renderAvailability() {
        clearTimeout(retryTimer);
        if (!panel || !state) return;
        const currentTime = now();
        const remaining = timestamp(state.next_allowed_at) - currentTime;
        const leaseRemaining = timestamp(state.lease_expires_at) - currentTime;
        const cooling = remaining > 0;
        const syncing = busy || leaseRemaining > 0;
        const expired = state.status === "syncing" && !syncing;
        panel.dataset.status = syncing ? "syncing" : expired ? "superseded" : state.status;
        syncButton.disabled = syncing || cooling || !state.connected;

        const retry = document.querySelector("[data-steam-retry]");
        const seconds = Math.max(0, Math.ceil(remaining / 1000));
        retry.hidden = !cooling;
        if (cooling) retry.textContent = `Try again in ${formatDuration(seconds)}`;
        if (isActive()) {
            const nextSecond = cooling ? remaining - (seconds - 1) * 1000 : Infinity;
            const leaseEnd = leaseRemaining > 0 ? leaseRemaining : Infinity;
            const delay = Math.min(nextSecond, leaseEnd);
            if (Number.isFinite(delay)) retryTimer = setTimeout(renderAvailability, Math.max(1, delay));
        }
        const ready = !syncing && !cooling && (expired || state.status === "cooldown");
        const syncMessage = busy ? "Syncing your Steam library…" : message || state.message;
        const statusMessage = ready ? "You can sync again now." : syncMessage;
        if (feedback.textContent !== statusMessage) feedback.textContent = statusMessage;
    }

    function render() {
        renderAvailability();
        if (!panel || !state) return;
        updateText("[data-steam-connection]", state.connected ? "Connected" : "Not Connected");
        updateText("[data-steam-count]", String(state.games_count));
        updateText("[data-steam-auto]", state.auto_sync_enabled ? "Enabled" : "Disabled");
        const lastSynced = document.querySelector("[data-steam-last-synced]");
        lastSynced.textContent = state.last_synced_at ? dateFormat.format(timestamp(state.last_synced_at)) : "Never";
        if (state.last_synced_at) lastSynced.setAttribute("datetime", state.last_synced_at);
        else lastSynced.removeAttribute("datetime");

        for (const element of document.querySelectorAll("[data-steam-connected]")) element.hidden = !state.connected;
        for (const element of document.querySelectorAll("[data-steam-disconnected]")) element.hidden = state.connected;
        if (settings) {
            const stale = state.connection_id !== initialConnection;
            document.querySelector("[data-steam-connection-details]").hidden = stale;
            document.querySelector("[data-steam-manage-stale]").hidden = !stale;
            toggleButton.disabled = updatingSettings || busy || stale;
            settings.elements.enabled.value = state.auto_sync_enabled ? "false" : "true";
            updateText("[data-steam-toggle]", state.auto_sync_enabled ? "Disable Auto Sync" : "Enable Auto Sync");
        }
    }

    function coverFallback(image) {
        if (image.dataset.fallback && !image.dataset.fallbackAttempted) {
            image.dataset.fallbackAttempted = "true";
            image.src = image.dataset.fallback;
        } else {
            image.remove();
        }
    }

    async function refreshLibrary() {
        document.dispatchEvent(new Event("gamehub:steam-library-changed"));
        if (!fragment) return;
        const version = ++refreshVersion;
        const sections = fragment.querySelectorAll("[data-steam-section]");
        if (!state?.connected) {
            for (const section of sections) section.replaceChildren();
            return;
        }
        const url = new URL(window.location.href);
        url.searchParams.set("fragment", "1");
        try {
            const response = await fetch(url);
            if (!response.ok || response.redirected) throw new Error();
            const markup = await response.text();
            if (version !== refreshVersion) return;
            const template = document.createElement("template");
            template.innerHTML = markup;
            for (const section of sections) {
                const replacement = template.content.querySelector(`[data-steam-section="${section.dataset.steamSection}"]`);
                if (replacement) section.replaceChildren(...replacement.childNodes);
            }
            for (const image of fragment.querySelectorAll(".sl-cover-image")) {
                if (image.complete && !image.naturalWidth) coverFallback(image);
            }
        } catch {
            if (version === refreshVersion) {
                message = "Could not refresh the displayed Steam library. Reopen this page to see the latest saved data.";
                render();
            }
        }
    }

    function applyState(value) {
        if (typeof value?.connected !== "boolean" || !Number.isInteger(value.games_count)) {
            throw new Error("Invalid Steam status");
        }
        const changed = state && (value.last_synced_at !== state.last_synced_at || value.connection_id !== state.connection_id);
        if (state?.lease_expires_at !== value.lease_expires_at) polls = 0;
        state = value;
        if (Number.isFinite(value.server_time_ms)) {
            serverTime = value.server_time_ms;
            receivedAt = performance.now();
        }
        if (changed) void refreshLibrary();
    }

    async function enrichLibrary() {
        enrichmentPending = false;
        enriching = true;
        try {
            const response = await fetch(bootstrap.dataset.enrichUrl, {
                method: "POST", headers, body: new FormData(bootstrap),
                signal: AbortSignal.timeout(60000),
            });
            if (!response.ok || response.redirected) throw new Error("Could not refresh game details");
            const result = await response.json();
            if (result.changed) void refreshLibrary();
            if (result.outcome === "partial") {
                message = "Steam library is available. Some game details could not be refreshed.";
                render();
            }
        } catch {
            message = "Steam library is available. Game details could not be refreshed.";
            render();
        } finally {
            enriching = false;
        }
    }

    async function runSync(mode) {
        if (busy || updatingSettings) return;
        busy = true;
        message = "";
        render();
        try {
            if (syncNeedsVerification) {
                const status = await fetch(bootstrap.dataset.statusUrl, {headers, signal: AbortSignal.timeout(10000)});
                if (status.redirected || status.status === 401) {
                    message = "Your session ended. Sign in again to sync Steam.";
                    return;
                }
                if (!status.ok) throw new Error("Could not verify Steam status");
                const lastAttempt = state?.last_sync_attempt_at;
                applyState(await status.json());
                syncNeedsVerification = false;
                if (!state.connected || timestamp(state.lease_expires_at) > now() ||
                    timestamp(state.next_allowed_at) > now() || state.last_sync_attempt_at !== lastAttempt) return;
            }
            const data = new FormData(bootstrap);
            data.set("mode", mode);
            const response = await fetch(bootstrap.action, {
                method: "POST", headers, body: data, signal: AbortSignal.timeout(90000),
            });
            if (response.redirected || response.status === 401) {
                message = "Your session ended. Sign in again to sync Steam.";
                return;
            }
            const result = await response.json();
            if (typeof result?.outcome !== "string") throw new Error("Invalid sync response");
            if (result.steam) applyState(result.steam);
            if (mode === "manual" || result.outcome === "success" || !response.ok) message = result.message;
            if (mode === "initial" && !["syncing", "busy", "cooldown"].includes(result.outcome)) initialCheck = false;
            if (result.outcome === "success") {
                initialCheck = false;
                enrichmentPending = Boolean(bootstrap.dataset.enrichUrl);
            }
        } catch {
            syncNeedsVerification = true;
            message = "Could not confirm the sync result. Try again to check the current status.";
        } finally {
            busy = false;
            resume();
        }
    }

    async function checkStatus() {
        if (busy || updatingSettings || !isActive()) return;
        polls += 1;
        try {
            const response = await fetch(bootstrap.dataset.statusUrl, {headers, signal: AbortSignal.timeout(10000)});
            if (response.ok && !response.redirected && !busy && !updatingSettings) {
                const value = await response.json();
                if (!busy && !updatingSettings) {
                    message = "";
                    applyState(value);
                }
            }
        } catch {
            // The existing status and library remain useful if the check fails.
        }
        resume();
    }

    function resume() {
        clearTimeout(autoTimer);
        clearTimeout(statusTimer);
        render();
        if (!isActive() || busy || updatingSettings) return;
        if (enrichmentPending && !enriching) void enrichLibrary();
        if (state?.status === "syncing" && polls < 4) {
            const delay = polls < 3 ? 1500 * (2 ** polls) : wait(timestamp(state.lease_expires_at));
            statusTimer = setTimeout(checkStatus, Math.max(delay, 500));
        }
        if (!loginCheck && !initialCheck && !(panel?.hasAttribute("data-steam-periodic") && state?.auto_sync_enabled)) return;
        const due = initialCheck ? timestamp(state?.next_allowed_at) : loginCheck ? 0 : timestamp(state?.next_auto_at);
        const deadline = Math.max(nextCheck, due, timestamp(state?.lease_expires_at));
        autoTimer = setTimeout(() => {
            if (!isActive() || busy || updatingSettings) return;
            if (deadline > now()) {
                resume();
                return;
            }
            loginCheck = false;
            if (state) nextCheck = now() + state.auto_interval_seconds * 1000;
            return runSync(initialCheck ? "initial" : "auto");
        }, wait(deadline));
    }

    manual?.addEventListener("submit", event => {
        event.preventDefault();
        if (!syncButton.disabled) return runSync("manual");
    });

    settings?.addEventListener("submit", async event => {
        event.preventDefault();
        if (updatingSettings || busy) return;
        updatingSettings = true;
        message = "";
        render();
        try {
            const response = await fetch(settings.action, {method: "POST", headers, body: new FormData(settings)});
            if (response.redirected) throw new Error();
            const value = await response.json();
            if (response.ok) {
                applyState(value);
                message = value.auto_sync_enabled ? "Automatic sync enabled." : "Automatic sync disabled.";
            } else {
                if (value.steam) applyState(value.steam);
                message = value.message;
            }
        } catch {
            message = "Could not save your Steam sync setting. Please try again.";
        } finally {
            updatingSettings = false;
            resume();
        }
    });

    if (dialog) {
        const opener = document.querySelector("[data-steam-disconnect-open]");
        const close = document.querySelector("[data-steam-disconnect-close]");
        const form = document.querySelector("[data-steam-disconnect-form]");
        const confirm = document.querySelector("[data-steam-disconnect-confirm]");
        let submitting = false;
        opener.addEventListener("click", () => dialog.showModal());
        close.addEventListener("click", () => dialog.close());
        dialog.addEventListener("close", () => opener.focus({preventScroll: true}));
        form.addEventListener("submit", event => {
            if (!dialog.open || submitting) {
                event.preventDefault();
                return;
            }
            submitting = true;
            confirm.disabled = true;
        });
    }
    document.getElementById("steamLibrarySort")?.addEventListener("change", event => event.target.form.requestSubmit());
    if (fragment) {
        fragment.addEventListener("error", event => {
            if (event.target.matches?.(".sl-cover-image")) coverFallback(event.target);
        }, true);
        for (const image of fragment.querySelectorAll(".sl-cover-image")) {
            if (image.complete && !image.naturalWidth) coverFallback(image);
        }
    }
    document.addEventListener("visibilitychange", resume);
    window.addEventListener("focus", resume);
    window.addEventListener("blur", resume);
    resume();
});
