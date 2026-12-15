const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function loadScript(filename, globals) {
    const file = path.join(__dirname, "../../games/static/games/js", filename);
    vm.runInNewContext(readFileSync(file, "utf8"), {
        URL, AbortController, AbortSignal, setTimeout, clearTimeout, addEventListener() {}, ...globals,
    });
}

function detailForm() {
    const events = {};
    const requests = [];
    const output = {replaceChildren(result) { this.textContent = result; }};
    const back = {dataset: {scope: "local"}};
    const clear = {hidden: true};
    const form = {
        action: "/demo/teammates/1/compare/",
        querySelector(selector) { return selector === "[data-fit-output]" ? output : clear; },
        addEventListener(name, callback) { events[name] = callback; },
    };
    const location = {origin: "http://127.0.0.1:8000", pathname: "/demo/teammates/1/"};
    const history = {replaceState(state, unused, url) { this.url = url; }};
    const composition = {querySelectorAll: () => []};
    class DOMParser {
        parseFromString(result) {
            return {querySelector: selector => ({
                "[data-team-back]": back, ".teammates-fit-result": result,
                ".teammates-composition": composition,
            })[selector]};
        }
    }
    loadScript("teammates-fit.js", {
        document: {
            getElementById: () => form,
            querySelector: selector => selector === "[data-team-back]" ? back : composition,
        },
        history, location, DOMParser,
        FormData: class extends Map {
            constructor(source) { super([["fit-role", source.role]]); }
        },
        setTimeout(callback) { callback(); },
        fetch(url, options) {
            return new Promise(resolve => requests.push({
                url, options,
                reply(result, ok = true) {
                    resolve({ok, redirected: true, url: location.origin + location.pathname + "?fit=opaque",
                        text: async () => result});
                },
            }));
        },
    });
    function choose(role) {
        form.role = role;
        events.change({target: {name: "fit-role"}});
        return requests.at(-1);
    }
    return {choose, events, requests, history, output, clear};
}

test("A new fit answer submits the current selection and supersedes the older response", async () => {
    const {choose, history, output, clear} = detailForm();
    const older = choose("tank");
    const newer = choose("flex");
    assert.equal(older.options.signal.aborted, true);
    assert.equal(newer.options.method, "POST");
    assert.equal(newer.options.body.get("fit-role"), "flex");
    assert.equal(newer.options.body.get("compare"), "1");
    newer.reply("New result");
    await new Promise(setImmediate);
    older.reply("Old result");
    await new Promise(setImmediate);
    assert.equal(output.textContent, "New result");
    assert.equal(clear.hidden, false);
    assert.equal(history.url, "/demo/teammates/1/?fit=opaque#team-fit");
});

test("Fit errors leave Check fit available for a manual retry", async () => {
    const {choose, events, requests, output} = detailForm();
    choose("flex").reply("", false);
    await new Promise(setImmediate);
    assert.match(output.textContent, /retry/);
    events.submit({preventDefault() {}});
    requests.at(-1).reply("Recalculated");
    await new Promise(setImmediate);
    assert.equal(output.textContent, "Recalculated");
});
