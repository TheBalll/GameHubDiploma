const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const script = readFileSync(join(__dirname, "../../games/static/games/js/steam-sync.js"), "utf8");
const now = Date.parse("2026-01-01T10:00:00Z");
const interval = 15 * 60 * 1000;
const iso = value => new Date(value).toISOString();

function harness({ login = false, auto = false, periodic = true, focused = true, present = true,
                   enrichment = false, changes = {}, clockOffset = 0 } = {}) {
    class Element {
        constructor(attributes = []) {
            this.attributes = new Map(attributes.map(name => [name, ""]));
            this.dataset = {};
            this.elements = { enabled: { value: "" } };
            this.events = {};
            this.textContent = "";
        }
        addEventListener(name, callback) { this.events[name] = callback; }
        hasAttribute(name) { return this.attributes.has(name); }
        setAttribute(name, value) { this.attributes.set(name, value); }
        removeAttribute(name) { this.attributes.delete(name); }
        dispatchEvent(event) { return this.events[event.type]?.(event); }
    }

    const state = {
        connection_id: 1, connected: true, games_count: 7, auto_sync_enabled: auto,
        auto_interval_seconds: 900, status: "connected", message: "Ready",
        last_synced_at: null, next_auto_at: null, next_allowed_at: null, ...changes,
    };
    const document = new Element();
    const window = new Element();
    const bootstrap = new Element(login ? ["data-login"] : []);
    bootstrap.action = "/steam/sync/";
    bootstrap.dataset.statusUrl = "/steam/sync/status/";
    if (enrichment) bootstrap.dataset.enrichUrl = "/steam/sync/enrich/";
    const panel = new Element(periodic ? ["data-steam-periodic"] : []);
    const names = ["manual", "settings", "sync-now", "toggle", "message", "last-synced", "count", "connection", "auto",
                   "retry", "disconnect-dialog", "disconnect-open", "disconnect-close", "disconnect-form",
                   "disconnect-confirm", "connection-details", "manage-stale"];
    const fields = Object.fromEntries(names.map(name => [name, new Element()]));
    fields.settings.action = "/steam/sync/settings/";
    fields["disconnect-dialog"].showModal = () => { fields["disconnect-dialog"].open = true; };
    fields["disconnect-dialog"].close = () => {
        fields["disconnect-dialog"].open = false;
        fields["disconnect-dialog"].dispatchEvent({ type: "close" });
    };
    let restoredFocus = false;
    fields["disconnect-open"].focus = options => { restoredFocus = options.preventScroll; };
    document.visibilityState = focused ? "visible" : "hidden";
    document.hasFocus = () => focused;
    document.querySelectorAll = () => [];
    document.querySelector = selector => {
        if (selector === "[data-steam-bootstrap]") return bootstrap;
        if (selector === "[data-steam-panel]") return present ? panel : null;
        return present ? fields[selector.slice(12, -1)] ?? null : null;
    };
    document.getElementById = id => id === "steam-sync-state" ? { textContent: JSON.stringify(state) } : null;

    let time = now;
    let identifier = 0;
    const timers = new Map();
    const calls = [];
    const replies = [];
    let refreshes = 0;
    document.addEventListener("gamehub:steam-library-changed", () => { refreshes++; });
    runInNewContext(script, {
        document, window, Intl, AbortSignal,
        Date: { parse: Date.parse, now: () => time + clockOffset },
        performance: { now: () => time - now },
        Event: class { constructor(type) { this.type = type; } },
        FormData: class extends Map { constructor() { super(); } },
        setTimeout: (callback, delay) => { timers.set(++identifier, { callback, at: time + delay }); return identifier; },
        clearTimeout: id => timers.delete(id),
        async fetch(url, args) {
            calls.push([url, args?.body?.get("mode")]);
            const result = await replies.shift();
            return { ok: result?.ok ?? true, json: async () => result };
        },
    });
    document.dispatchEvent({ type: "DOMContentLoaded" });

    const event = { type: "submit", preventDefault() {} };
    return {
        state, fields, calls, replies, panel, refreshes: () => refreshes,
        submit: () => fields.manual.dispatchEvent(event),
        toggle: () => fields.settings.dispatchEvent(event),
        disconnect: () => fields["disconnect-open"].dispatchEvent({ type: "click" }),
        closeDisconnect: () => fields["disconnect-close"].dispatchEvent({ type: "click" }),
        confirmDisconnect: () => {
            let prevented = false;
            fields["disconnect-form"].dispatchEvent({ type: "submit", preventDefault() { prevented = true; } });
            return !prevented;
        },
        restoredFocus: () => restoredFocus,
        timers: () => timers.size,
        changeClientClock: offset => { clockOffset = offset; },
        focus: value => {
            focused = value;
            document.visibilityState = value ? "visible" : "hidden";
            document.dispatchEvent({ type: "visibilitychange" });
        },
        async advance(ms) {
            const target = time + ms;
            while (true) {
                const next = [...timers].filter(([, timer]) => timer.at <= target)
                    .sort((a, b) => a[1].at - b[1].at)[0];
                if (!next) break;
                timers.delete(next[0]);
                time = next[1].at;
                await next[1].callback();
            }
            time = target;
        },
    };
}

test("sync confirms success before updating last sync and game count and blocks duplicate clicks", async () => {
    const app = harness();
    let resolve;
    app.replies.push(new Promise(done => { resolve = done; }));
    const pending = app.submit();
    assert.equal(app.panel.dataset.status, "syncing");
    assert.equal(app.fields["sync-now"].disabled, true);
    assert.equal(app.fields["last-synced"].textContent, "Never");
    await app.submit();
    assert.equal(app.calls.length, 1);
    resolve({ outcome: "success", message: "Synced", steam: {
        ...app.state, status: "cooldown", games_count: 9, last_synced_at: iso(now), next_allowed_at: iso(now + 60000),
    } });
    await pending;
    assert.equal(app.fields.message.textContent, "Synced");
    assert.equal(app.fields.count.textContent, "9");
    assert.equal(app.fields["last-synced"].attributes.get("datetime"), iso(now));
    assert.equal(app.refreshes(), 1);
    assert.equal(app.fields["sync-now"].disabled, true);
    await app.advance(60000);
    assert.equal(app.fields["sync-now"].disabled, false);
    assert.equal(app.fields.retry.hidden, true);
});

test("failed sync keeps the latest saved library and shows retry information", async () => {
    const app = harness({ changes: { last_synced_at: iso(now - interval) } });
    app.replies.push({ outcome: "invalid", message: "Steam returned incomplete library data.", steam: {
        ...app.state, status: "cooldown", next_allowed_at: iso(now + 60000),
    } });
    await app.submit();
    assert.equal(app.fields.message.textContent, "Steam returned incomplete library data.");
    assert.equal(app.fields.count.textContent, "7");
    assert.equal(app.refreshes(), 0);
    assert.equal(app.fields.retry.hidden, false);
});

test("periodic checks pause when hidden, run on return and respect due time", async () => {
    const app = harness({ auto: true, focused: false });
    await app.advance(2 * interval);
    assert.equal(app.calls.length, 0);
    app.replies.push({ outcome: "fresh", steam: { ...app.state, next_auto_at: iso(now + 3 * interval) } });
    app.focus(true);
    await app.advance(0);
    assert.deepEqual(app.calls, [["/steam/sync/", "auto"]]);
    app.focus(false);
    await app.advance(interval + 1);
    assert.equal(app.calls.length, 1);
    app.replies.push({ outcome: "fresh", steam: app.state });
    app.focus(true);
    await app.advance(0);
    assert.equal(app.calls.length, 2);
});

test("login schedules one backend check on another page", async () => {
    const app = harness({ login: true, present: false });
    app.replies.push({ outcome: "disabled", steam: app.state });
    await app.advance(0);
    await app.advance(5 * interval);
    assert.deepEqual(app.calls, [["/steam/sync/", "auto"]]);
});

test("another tab finishing a sync updates the visible library through the status endpoint", async () => {
    const app = harness({ changes: { status: "syncing", lease_expires_at: iso(now + 90000) } });
    app.replies.push({ ...app.state, status: "fresh", last_synced_at: iso(now + 1000), lease_expires_at: null });
    await app.advance(1500);
    assert.deepEqual(app.calls, [["/steam/sync/status/", undefined]]);
    assert.equal(app.refreshes(), 1);
    assert.equal(app.fields["sync-now"].disabled, false);
});

test("checks server state after a lost sync response without repeating the POST", async () => {
    const app = harness({periodic: false});
    app.replies.push(null);
    await app.submit();
    assert.match(app.fields.message.textContent, /Could not confirm/);
    app.replies.push({...app.state, last_sync_attempt_at: iso(now), last_synced_at: iso(now), games_count: 8});
    await app.submit();
    assert.deepEqual(app.calls, [["/steam/sync/", "manual"], ["/steam/sync/status/", undefined]]);
    assert.equal(app.fields.count.textContent, "8");
});

test("toggle waits for the server and opening confirmation does not disconnect", async () => {
    const app = harness({ periodic: false });
    app.replies.push({ ...app.state, auto_sync_enabled: true });
    await app.toggle();
    assert.equal(app.fields.toggle.textContent, "Disable Auto Sync");
    assert.equal(app.fields.settings.elements.enabled.value, "false");
    app.disconnect();
    assert.equal(app.fields["disconnect-dialog"].open, true);
    assert.deepEqual(app.calls, [["/steam/sync/settings/", undefined]]);
});

test("enrichment runs in a separate request after showing the saved sync result", async () => {
    const app = harness({ enrichment: true });
    let finishEnrichment;
    app.replies.push({ outcome: "success", message: "Synced", steam: {
        ...app.state, status: "fresh", games_count: 9, last_synced_at: iso(now),
    } }, new Promise(done => { finishEnrichment = done; }));
    await app.submit();
    assert.deepEqual(app.calls, [["/steam/sync/", "manual"], ["/steam/sync/enrich/", undefined]]);
    assert.equal(app.fields.message.textContent, "Synced");
    assert.equal(app.fields.count.textContent, "9");
    assert.equal(app.refreshes(), 1);
    finishEnrichment({ changed: false });
    await Promise.resolve();
    assert.equal(app.fields.message.textContent, "Synced");
});

test("cooldown displays singular and plural time and unlocks without sending HTTP", async () => {
    const app = harness({ changes: { status: "cooldown", next_allowed_at: iso(now + 60000) } });
    for (const [advance, label] of [[0, "1 minute"], [1000, "59 seconds"], [29000, "30 seconds"], [29000, "1 second"]]) {
        await app.advance(advance);
        assert.equal(app.fields.retry.textContent, `Try again in ${label}`);
        assert.equal(app.fields["sync-now"].disabled, true);
        assert.equal(app.timers(), 1);
    }
    await app.advance(1000);
    assert.equal(app.fields.retry.hidden, true);
    assert.equal(app.fields["sync-now"].disabled, false);
    assert.equal(app.fields.message.textContent, "You can sync again now.");
    assert.equal(app.timers(), 0);
    assert.equal(app.calls.length, 0);
});

test("Retry-After uses server time and corrects for clock changes and a hidden tab", async () => {
    const twoHours = (2 * 3600 + 1 * 60 + 2) * 1000;
    const app = harness({
        clockOffset: 3 * interval,
        changes: { status: "cooldown", server_time_ms: now, next_allowed_at: iso(now + twoHours) },
    });
    assert.equal(app.fields.retry.textContent, "Try again in 2 hours 1 minute 2 seconds");
    app.focus(false);
    assert.equal(app.timers(), 0);
    app.changeClientClock(-3 * interval);
    await app.advance(twoHours - 1400);
    app.focus(true);
    assert.equal(app.fields.retry.textContent, "Try again in 2 seconds");
    assert.equal(app.fields["sync-now"].disabled, true);
    app.focus(false);
    await app.advance(1500);
    app.focus(true);
    assert.equal(app.fields.retry.hidden, true);
    assert.equal(app.fields["sync-now"].disabled, false);
    assert.equal(app.calls.length, 0);
});

test("a backend response recalibrates the countdown and a lease still blocks an expired cooldown", async () => {
    const app = harness({ clockOffset: 3 * interval });
    app.replies.push({ outcome: "syncing", message: "Another sync is running.", steam: {
        ...app.state, status: "syncing", server_time_ms: now,
        next_allowed_at: iso(now + 1000), lease_expires_at: iso(now + 3000),
    } });
    await app.submit();
    assert.equal(app.fields.retry.textContent, "Try again in 1 second");
    await app.advance(1000);
    assert.equal(app.fields.retry.hidden, true);
    assert.equal(app.fields["sync-now"].disabled, true);
    app.focus(false);
    await app.advance(2000);
    app.focus(true);
    assert.equal(app.fields["sync-now"].disabled, false);
    assert.equal(app.calls.length, 1);
});

test("Close restores focus and the confirmation form accepts only one open-dialog submission", () => {
    const app = harness();
    assert.equal(app.confirmDisconnect(), false);
    app.disconnect();
    app.closeDisconnect();
    assert.equal(app.fields["disconnect-dialog"].open, false);
    assert.equal(app.restoredFocus(), true);
    assert.equal(app.fields["disconnect-confirm"].disabled, undefined);
    app.disconnect();
    assert.equal(app.confirmDisconnect(), true);
    assert.equal(app.fields["disconnect-confirm"].disabled, true);
    assert.equal(app.confirmDisconnect(), false);
    assert.equal(app.calls.length, 0);
});
