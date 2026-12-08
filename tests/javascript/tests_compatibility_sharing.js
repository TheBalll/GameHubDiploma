const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {runInNewContext} = require("node:vm");

const source = path => readFileSync(join(__dirname, "../../games", path), "utf8");
const script = source("static/games/js/compatibility-sharing.js");
const template = source("templates/games/_compatibility_settings.html");
const tick = () => new Promise(resolve => setImmediate(resolve));

function setup(replies, peer = false) {
    const nodes = {fieldset: {}, button: {}, "[data-sharing-status]": {}};
    const actions = {};
    const panel = {hidden: false, querySelector: () => form};
    const form = {
        action: "/profile/compatibility-sharing/", dataset: {account: "4"},
        querySelector: selector => nodes[selector],
        addEventListener: (event, fn) => { actions[event] = fn; },
    };
    const requests = [];
    let reloads = 0;
    runInNewContext(script, {
        document: {querySelector: selector => selector === "[data-compatibility-settings]" && peer ? null : panel},
        window: {
            addEventListener: (event, fn) => { actions[event] = fn; },
            location: {reload: () => { reloads += 1; }},
        },
        AbortController, AbortSignal,
        FormData: class {
            get(name) { return name === "mode" ? "friends" : "fixture-csrf"; }
        },
        fetch: async (url, options) => {
            requests.push({url, options});
            return replies.shift();
        },
    });
    return {nodes, actions, panel, requests, reloads: () => reloads,
        save: () => actions.submit({preventDefault() {}})};
}

test("renders just the three sharing choices and uses a CSRF form for the owner", () => {
    assert.deepEqual([...template.matchAll(/name="mode" value="([^"]+)"/g)].map(match => match[1]),
                     ["private", "friends", "individual"]);
    assert.match(template, /csrf_token/);
    assert.match(template, /Save Settings/);
    assert.match(template, /user_profile.compatibility_sharing_mode == 'friends' %}checked/);
});

test("one save locks controls while pending, then shows success", async () => {
    let respond;
    const ui = setup([new Promise(resolve => { respond = resolve; })]);
    ui.save();
    ui.save();
    assert.equal(ui.requests.length, 1);
    assert.equal(ui.requests[0].options.method, "POST");
    assert.equal(ui.requests[0].options.body.get("csrfmiddlewaretoken"), "fixture-csrf");
    assert.equal(ui.requests[0].options.headers["X-GameHub-Account"], "4");
    assert.equal(ui.nodes.fieldset.disabled, true);
    assert.match(ui.nodes["[data-sharing-status]"].textContent, /Saving settings/);
    respond({ok: true, json: async () => ({mode: "friends"})});
    await tick();
    assert.equal(ui.nodes.button.disabled, false);
    assert.match(ui.nodes["[data-sharing-status]"].textContent, /Sharing settings saved/);
});

test("renders a failed save and allows another deliberate attempt", async () => {
    const ui = setup([{ok: false, json: async () => ({error: "Sharing settings are busy."})}]);
    await ui.save();
    assert.equal(ui.nodes["[data-sharing-status]"].textContent, "Sharing settings are busy.");
    assert.equal(ui.nodes.button.disabled, false);
    assert.equal(ui.requests.length, 1);
});

test("Back Forward hides stale settings and peer controls and ignores a late save response", async () => {
    let respond;
    const ui = setup([new Promise(resolve => { respond = resolve; })]);
    ui.save();
    ui.actions.pagehide();
    assert.equal(ui.panel.hidden, true);
    assert.equal(ui.requests[0].options.signal.aborted, true);
    respond({ok: true, json: async () => ({mode: "friends"})});
    await tick();
    assert.doesNotMatch(ui.nodes["[data-sharing-status]"].textContent, /saved/);
    ui.actions.pageshow({persisted: true});
    assert.equal(ui.reloads(), 1);

    const peer = setup([], true);
    peer.actions.pagehide();
    assert.equal(peer.panel.hidden, true);
    peer.actions.pageshow({persisted: true});
    assert.equal(peer.reloads(), 1);
});
