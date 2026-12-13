const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { Script } = require("node:vm");

const script = new Script(readFileSync(join(__dirname, "../../games/static/games/js/search.js"), "utf8"));

test("ignores delayed suggestions and recovers after a malformed response", async () => {
    class Element {
        constructor() {
            this.children = [];
            this.classList = new Set();
            this.classList.remove = this.classList.delete;
        }
        addEventListener(name, callback) { this[name] = callback; }
        appendChild(node) { this.children.push(node); }
        replaceChildren(...nodes) { this.children = nodes; }
        setAttribute() {}
    }

    const input = new Element();
    const results = new Element();
    let finish;
    const responses = [
        new Promise(resolve => { finish = resolve; }),
        {ok: true, json: async () => ({games: [{id: 2, title: "Current", genre: "Puzzle", release_year: 0}]})},
        {ok: true, json: async () => ({invalid: true})},
        {ok: true, json: async () => ({games: []})},
    ];
    script.runInNewContext({
        AbortController, AbortSignal,
        document: {getElementById: id => id === "game-search" ? input : results, createElement: () => new Element()},
        fetch: () => responses.shift(),
    });
    input.value = "older";
    const pending = input.input();
    input.value = "current";
    await input.input();
    finish({ok: true, json: async () => ({games: [{id: 1, title: "Delayed"}]})});
    await pending;
    assert.equal(results.children[0].children[0].textContent, "Current");
    assert.equal(results.children[0].children[1].textContent, "Puzzle • Unknown");

    await input.input();
    assert.equal(results.children[0].textContent, "Search is temporarily unavailable.");
    await input.input();
    assert.equal(results.children[0].textContent, "No games found");
});
