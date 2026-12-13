const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { Script } = require("node:vm");

const script = new Script(readFileSync(join(__dirname, "../../games/static/games/js/profile-insights.js"), "utf8"));

function setup() {
    const listeners = {};
    const listen = (event, callback) => { listeners[event] = callback; };
    const requests = [];
    const message = {};
    const bars = [];
    const style = {};
    const summary = {};
    const details = { open: false };
    let replacements = 0;
    let reloads = 0;
    let focused = false;
    const current = {
        setAttribute() {}, removeAttribute() {},
        querySelector: name => name === "summary" ? summary : { open: true },
        replaceWith() { replacements++; },
    };
    const updated = {
        querySelector: name => name === "details" ? details : { focus() { focused = true; } },
    };
    function chart(total, values) {
        return {
            dataset: { total },
            querySelectorAll: () => values.map(value => ({
                dataset: { value }, after: bar => bars.push(bar),
            })),
        };
    }
    const panel = {
        dataset: { account: "7" },
        querySelector: name => name === "[data-statistics]" ? current : message,
        querySelectorAll: () => [chart("10", ["3", "7", "0"]), chart(undefined, ["4", "2"])],
    };
    script.runInNewContext({
        AbortController, setTimeout, clearTimeout, addEventListener: listen,
        fetch: (url, options) => new Promise(resolve => requests.push({ url, options, resolve })),
        location: { reload() { reloads++; } },
        DOMParser: class {
            parseFromString(html) { return { querySelector: () => html === "valid" ? updated : null }; }
        },
        document: {
            addEventListener: listen, activeElement: summary, documentElement: { style },
            querySelector: () => panel,
            createElement() {
                return {
                    setAttribute(name, value) { this[name] = value; },
                    style: { setProperty(name, value) { this[name] = value; } },
                };
            },
        },
    });
    return {
        bars, message, requests, listeners, style, refresh: listeners["gamehub:steam-library-changed"],
        state: () => ({ replacements, reloads, focused, open: details.open }),
    };
}

test("collection shares use the total, overlapping genres use the maximum and bars are decorative", () => {
    const { bars } = setup();
    assert.deepEqual(bars.map(bar => bar.style["--share"]), ["30%", "70%", "0%", "100%", "50%"]);
    assert.ok(bars.every(bar => bar["aria-hidden"] === "true"));
});

test("only the latest private refresh replaces statistics and preserves disclosure and focus", async () => {
    const view = setup();
    const first = view.refresh();
    const next = view.refresh();
    const [old, latest] = view.requests;
    assert.equal(old.options.signal.aborted, true);
    assert.equal(latest.url, "?fragment=statistics");
    assert.equal(latest.options.headers["X-GameHub-Account"], "7");
    assert.equal(latest.options.cache, "no-store");
    latest.resolve({ ok: true, text: async () => "valid" });
    await next;
    old.resolve({ status: 403 });
    await first;
    assert.deepEqual(view.state(), { replacements: 1, reloads: 0, focused: true, open: true });
});

test("malformed fragments preserve the current view and expired or switched sessions force a reload", async () => {
    for (const response of [{ ok: true, text: async () => "bad" }, { redirected: true }, { status: 403 }]) {
        const view = setup();
        const completed = view.refresh();
        view.requests[0].resolve(response);
        await completed;
        assert.equal(view.state().replacements, 0);
        if (response.ok) {
            assert.match(view.message.textContent, /Reload to try again/);
        } else {
            assert.equal(view.style.display, "none");
            assert.equal(view.state().reloads, 1);
        }
    }
});

test("persisted page events hide private data and request a fresh profile", () => {
    const view = setup();
    view.listeners.pageshow({ persisted: false });
    assert.equal(view.state().reloads, 0);
    view.listeners.pagehide({ persisted: true });
    assert.equal(view.style.display, "none");
    view.listeners.pageshow({ persisted: true });
    assert.equal(view.state().reloads, 1);
});
