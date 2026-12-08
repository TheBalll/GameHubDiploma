const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {Script} = require("node:vm");

const source = path => readFileSync(join(__dirname, "../../games", path), "utf8");
const script = new Script(source("static/games/js/compatibility.js"));
const markup = source("templates/games/compatibility.html");

class Element {
    constructor(tag = "") {
        this.tag = tag;
        this.hidden = false;
        this.children = [];
        this.events = {};
        this.attributes = {};
        this.style = new Map();
        this.style.setProperty = this.style.set.bind(this.style);
        this.style.removeProperty = this.style.delete.bind(this.style);
    }

    addEventListener(name, callback) { this.events[name] = callback; }
    fire(name, event = {}) { return this.events[name]?.(event); }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    setAttribute(name, value) { this.attributes[name] = value; }
}

const dataUrl = "/compatibility/2/data/";
const nextUrl = dataUrl + "?page=2";
const tick = () => new Promise(resolve => setImmediate(resolve));
const game = (key, title = "Fixture Game") => ({
    key, title, cover_url: "javascript:alert(1)", details_url: "/games/2/",
});
const data = (override = {}) => ({
    compatibility_score: 59.599, sufficient_data: true, data_coverage: 80, common_games_count: 1,
    common_games: [game("gamehub:2", "<img src=x>")],
    components: [
        {kind: "common_games", score: 88.88, weight: 40},
        {kind: "genres", score: 25.5, weight: 25},
        {kind: "ratings", score: null, weight: 10},
        {kind: "activity", score: 42, weight: 15},
        {kind: "themes", score: null, weight: 5},
        {kind: "game_modes", score: null, weight: 5},
    ],
    shared_interests: {
        genres: {count: 1, names: ["<script>Fixture</script>"]},
        themes: {count: 1, names: []}, game_modes: {count: 0, names: []},
    },
    explanations: ["You have one game in common."], pagination: {next_url: null},
    ...override,
});
const response = (payload, status = 200) => ({ok: status >= 200 && status < 300, status, json: async () => payload});

function setup(...replies) {
    const root = new Element();
    const window = new Element();
    const document = new Element();
    const nodes = new Map();
    for (const name of ["state", "message", "retry", "results", "games", "more", "page-message",
        "stats", "explanations", "breakdown", "interests", "score", "ring", "insufficient", "empty"]) {
        assert.match(markup, new RegExp(`data-compatibility-${name}(?![a-z-])`));
        nodes.set(name, new Element(name));
    }
    const field = name => nodes.get(name);
    root.querySelector = selector => field(selector.slice("[data-compatibility-".length, -1));
    root.dataset = {url: dataUrl, account: "1"};
    document.createElement = tag => new Element(tag);
    document.querySelector = () => root;
    document.hidden = false;
    window.location = new URL("http://localhost/compatibility/2/");
    field("results").hidden = true;
    const calls = [];
    script.runInNewContext({
        document, window, URL, AbortController, AbortSignal,
        fetch: async (url, options) => {
            calls.push([String(url), options]);
            assert.ok(replies.length, "Unexpected fetch");
            const result = replies.shift();
            return typeof result === "function" ? result() : result;
        },
    });
    return {field, calls, document, window};
}

test("loading exposes no results and renders dynamic data, weights, safe text and rounded scores", async () => {
    let finish;
    const {field, calls} = setup(new Promise(resolve => { finish = resolve; }));
    assert.equal(field("results").hidden, true);
    assert.match(field("message").textContent, /Loading/);
    assert.equal(calls[0][1].headers["X-GameHub-Account"], "1");
    finish(response(data()));
    await tick();
    assert.equal(field("results").hidden, false);
    assert.equal(field("score").textContent, "60%");
    assert.equal(field("stats").children[0].children[1].textContent, "80%");
    assert.equal(field("breakdown").children[0].children[1].textContent, "89% · 40% weight");
    assert.match(field("breakdown").children[2].children[1].textContent, /^Unavailable/);
    assert.equal(field("games").children[0].children[1].textContent, "<img src=x>");
    assert.equal(field("games").children[0].children[0].children.length, 1);
    assert.equal(field("interests").children[0].children[1].children[0].textContent, "<script>Fixture</script>");
});

test("shows insufficient data and empty games distinctly from real zero similarity", async () => {
    const {field} = setup(response(data({
        compatibility_score: null, sufficient_data: false, data_coverage: 25,
        common_games: [], common_games_count: 0,
    })));
    await tick();
    assert.equal(field("score").textContent, "—");
    assert.equal(field("insufficient").hidden, false);
    assert.equal(field("empty").hidden, false);
    const other = setup(response(data({compatibility_score: 0})));
    await tick();
    assert.equal(other.field("score").textContent, "0%");
    assert.equal(other.field("insufficient").hidden, true);
});

test("appends the server page once, deduplicates titles by identity and stops when finished", async () => {
    const {field, calls} = setup(
        response(data({pagination: {next_url: nextUrl}})),
        response({common_games: [game("gamehub:2"), game("gamehub:3")], pagination: {next_url: null}}),
    );
    await tick();
    field("more").fire("click");
    field("more").fire("click");
    await tick();
    assert.equal(calls.length, 2);
    assert.equal(calls[1][0], "http://localhost" + nextUrl);
    assert.equal(field("games").children.length, 2);
    assert.equal(field("more").hidden, true);
});

test("offers manual retry on errors and refuses denied results", async () => {
    const {field, calls} = setup(response({}, 503), response({}, 403));
    await tick();
    assert.equal(field("retry").hidden, false);
    assert.equal(field("results").hidden, true);
    field("retry").fire("click");
    await tick();
    assert.equal(calls.length, 2);
    assert.equal(field("retry").hidden, true);
    assert.match(field("message").textContent, /sharing permissions/);
    assert.equal(field("results").hidden, true);
});

test("Back Forward hides the prior comparison and revalidates the permission", async () => {
    const {field, calls, window} = setup(response(data()), response({}, 403));
    await tick();
    assert.equal(field("games").children.length, 1);
    window.fire("pagehide", {persisted: true});
    assert.equal(field("results").hidden, true);
    assert.equal(field("games").children.length, 0);
    window.fire("pageshow", {persisted: true});
    await tick();
    assert.equal(calls.length, 2);
    assert.equal(field("results").hidden, true);
    assert.match(field("message").textContent, /unavailable/);
});

test("ignores a late response from before a tab permission recheck", async () => {
    let finish;
    const {field, calls, document} = setup(new Promise(resolve => { finish = resolve; }), response({}, 403));
    document.hidden = true;
    document.fire("visibilitychange");
    assert.equal(calls[0][1].signal.aborted, true);
    document.hidden = false;
    document.fire("visibilitychange");
    await tick();
    finish(response(data()));
    await tick();
    assert.equal(field("results").hidden, true);
    assert.equal(field("games").children.length, 0);
});
