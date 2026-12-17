const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {Script} = require("node:vm");

const script = new Script(readFileSync(join(__dirname, "../../games/static/games/js/add-to-library.js"), "utf8"));
const markup = readFileSync(join(__dirname, "../../games/templates/games/_game_detail_header.html"), "utf8");
const preview = "/recommendations/igdb/42/?ticket=preview";
const add = "/recommendations/igdb/42/add/";
const canonical = "/games/27/";

function response(payload, status = 200, headers = {}) {
    return {
        ok: status >= 200 && status < 300, status,
        json: async () => payload,
        headers: new Headers(headers),
    };
}

function setup(replies, external = true) {
    const form = {
        action: external ? add : "/games/27/add-to-library/",
        dataset: {statusUrl: external ? preview : undefined},
        addEventListener(name, handler) { this.submit = handler; },
    };
    const button = {disabled: false, textContent: "Add to My Library", classList: new Set()};
    const message = {hidden: true};
    const refresh = {hidden: true};
    const signIn = {hidden: true};
    const elements = {
        addToLibraryForm: form, addToLibraryButton: button, addToLibraryMessage: message,
        libraryAddRefreshLink: refresh, libraryAddSignInLink: signIn,
    };
    for (const id of Object.keys(elements)) assert.match(markup, new RegExp(`id="${id}"`));
    const calls = [], navigations = [], timers = [];
    let now = 100000;
    script.runInNewContext({
        document: {getElementById: id => elements[id], addEventListener: (name, handler) => handler()},
        window: {get sessionStorage() { throw new Error("Storage blocked"); }, location: {
            href: `https://example.test${external ? preview : canonical}`,
            replace: url => navigations.push(url),
            assign: url => navigations.push(url),
        }},
        fetch: async (url, options) => {
            calls.push([options.method || "GET", url, options.body]);
            assert.ok(replies.length, "Unexpected request");
            const reply = replies.shift();
            return typeof reply === "function" ? reply() : reply;
        },
        FormData: class {
            constructor() {
                this.fields = {csrfmiddlewaretoken: "csrf"};
                if (external) this.fields.token = "signed-add";
            }
        },
        Date: class extends Date { static now() { return now; } },
        setTimeout: (callback, delay) => timers.push({callback, delay}),
        AbortSignal, URL,
    });
    const submit = () => form.submit({preventDefault() {}});
    const expire = () => {
        const timer = timers.shift();
        now += timer.delay;
        timer.callback();
    };
    return {submit, expire, calls, navigations, refresh, signIn, message, button};
}

const requests = calls => calls.map(([method, url]) => [method, url]);

test("sends the signed form once and opens canonical details after confirmed success", async () => {
    let finish;
    const app = setup([new Promise(resolve => { finish = resolve; })]);
    const pending = app.submit();
    assert.equal(app.button.disabled, true);
    assert.equal(app.button.textContent, "Adding...");
    assert.deepEqual(app.navigations, []);
    await app.submit();
    assert.deepEqual(requests(app.calls), [["POST", add]]);
    assert.deepEqual(app.calls[0][2].fields, {csrfmiddlewaretoken: "csrf", token: "signed-add"});
    finish(response({success: true, created: true, details_url: canonical}));
    await pending;
    assert.deepEqual(app.navigations, [`https://example.test${canonical}`]);
});

test("keeps local Game Details in place and shows an inline confirmation", async () => {
    const app = setup([response({success: true, created: true, message: "Game added to library."})], false);
    await app.submit();
    assert.equal(app.button.disabled, true);
    assert.equal(app.button.textContent, "In My Library");
    assert.equal(app.message.textContent, "Game added to library.");
    assert.deepEqual(app.navigations, []);
});

test("verifies the local game after a lost response and keeps its details open", async () => {
    const app = setup([
        () => { throw new Error("Offline after save"); },
        response({saved: true, details_url: canonical}),
    ], false);
    await app.submit();
    assert.deepEqual(requests(app.calls), [
        ["POST", "/games/27/add-to-library/"], ["GET", "https://example.test/games/27/"],
    ]);
    assert.equal(app.button.textContent, "In My Library");
    assert.equal(app.button.disabled, true);
    assert.deepEqual(app.navigations, []);
});

test("an already saved game opens its canonical Details without repeating Add", async () => {
    const app = setup([response({success: true, created: false, details_url: canonical})]);
    await app.submit();
    assert.deepEqual(app.navigations, [`https://example.test${canonical}`]);
    assert.deepEqual(requests(app.calls), [["POST", add]]);
});

test("verifies saved state after a lost response and opens the confirmed game without a second POST", async () => {
    const app = setup([() => { throw new Error("Offline"); }, response({saved: true, details_url: canonical})]);
    await app.submit();
    assert.deepEqual(requests(app.calls), [["POST", add], ["GET", preview]]);
    assert.deepEqual(app.navigations, [`https://example.test${canonical}`]);
});

test("verifies again before a retry if the first verification failed", async () => {
    const app = setup([
        () => { throw new Error("Offline"); },
        response({}, 503),
        response({saved: false, details_url: null}),
        response({success: true, details_url: canonical}),
    ]);
    await app.submit();
    assert.match(app.message.textContent, /Could not verify/);
    assert.equal(app.button.disabled, false);
    await app.submit();
    assert.deepEqual(requests(app.calls), [["POST", add], ["GET", preview], ["GET", preview], ["POST", add]]);
    assert.deepEqual(app.navigations, [`https://example.test${canonical}`]);
});

test("ignores an unsafe success URL and verifies before navigating", async () => {
    const app = setup([
        response({success: true, details_url: "//external.invalid/"}),
        response({saved: false, details_url: null}),
    ]);
    await app.submit();
    assert.deepEqual(app.navigations, []);
    assert.match(app.message.textContent, /try adding it again/);
    assert.deepEqual(requests(app.calls), [["POST", add], ["GET", preview]]);
});

test("verifies the result of an unrecognized service failure before allowing another POST", async () => {
    const app = setup([response({error: "Gateway unavailable"}, 503), response({saved: true, details_url: canonical})]);
    await app.submit();
    assert.deepEqual(requests(app.calls), [["POST", add], ["GET", preview]]);
    assert.deepEqual(app.navigations, [`https://example.test${canonical}`]);
});

test("keeps the preview open on auth, token, or CSRF failures and offers recovery", async () => {
    for (const [status, code, message, link] of [
        [401, null, /Sign in again/, "signIn"], [403, "token_expired", /expired/, "refresh"],
        [403, "token_invalid", /unavailable/, "refresh"], [403, null, /Reload the page/, null],
    ]) {
        const app = setup([response({code, error: "Denied"}, status)]);
        await app.submit();
        assert.match(app.message.textContent, message);
        if (link) {
            assert.equal(app[link].hidden, false);
            assert.equal(app.button.disabled, true);
        }
        assert.deepEqual(requests(app.calls), [["POST", add]]);
        assert.deepEqual(app.navigations, []);
    }
});

test("honors Retry-After without an automatic retry", async () => {
    for (const header of ["5", new Date(105000).toUTCString()]) {
        const app = setup([response({code: "library_busy", error: "Your library is busy."}, 503, {"Retry-After": header})]);
        await app.submit();
        assert.match(app.message.textContent, /Retry available in 5 seconds/);
        assert.equal(app.button.disabled, true);
        await app.submit();
        app.expire();
        assert.equal(app.button.disabled, false);
        assert.deepEqual(requests(app.calls), [["POST", add]]);
        assert.deepEqual(app.navigations, []);
    }
});
