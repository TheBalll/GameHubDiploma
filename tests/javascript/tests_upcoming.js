const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {Script} = require("node:vm");

const read = path => readFileSync(join(__dirname, "../../games", path), "utf8");
const code = new Script(read("static/games/js/upcoming.js"));
const resultsMarkup = read("templates/games/_upcoming_results.html");
const pageMarkup = read("templates/games/upcoming.html");
const homeMarkup = read("templates/games/home.html");

class Element {
    constructor(hidden = false) {
        this.hidden = hidden;
        this.children = [];
        this.events = {};
        this.attributes = {};
        this.nodes = {};
        this.textContent = "";
        this.value = "";
    }

    addEventListener(name, handler) { this.events[name] = handler; }
    fire(name, event = {}) { return this.events[name]?.(event); }
    setAttribute(name, value) { this.attributes[name] = value; }
    removeAttribute(name) { delete this[name]; }
    querySelector(selector) { return this.nodes[selector] || null; }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    get options() { return this.children; }
}

const tick = () => new Promise(resolve => setImmediate(resolve));
const response = (data, status = 200, fields = {}) => ({
    ok: status >= 200 && status < 300, status, json: async () => data, ...fields,
});
const availableFilters = {
    genres: ["Adventure", "Puzzle"],
    platforms: [{id: 6, name: "Windows"}, {id: 48, name: "PlayStation"}],
    periods: [
        {value: "next_30_days", label: "Next 30 Days"}, {value: "next_3_months", label: "Next 3 Months"},
        {value: "next_6_months", label: "Next 6 Months"}, {value: "next_12_months", label: "Next 12 Months"},
        {value: "later", label: "Later"},
    ],
    sorts: [
        {value: "date_asc", label: "Release Date: Earliest First"},
        {value: "date_desc", label: "Release Date: Latest First"},
        {value: "title_asc", label: "Title: A–Z"}, {value: "title_desc", label: "Title: Z–A"},
    ],
};
const fixture = (id, fields = {}) => ({
    igdb_id: id, game_id: null, title: "Game " + id, cover_url: null, genres: ["Adventure"],
    platforms: [{id: 6, name: "Windows"}], library_status: null,
    release: {precision: "YYYYMMDD", display_date: "December 4, 2026", countdown_days: 5},
    details_action: {kind: "igdb", method: "GET", url: "https://www.igdb.com/games/game-" + id},
    library_action: {kind: "sign_in", method: "GET", url: "/login/?next=/upcoming/"},
    ...fields,
});
const external = (id, token = "example-token") => fixture(id, {
    details_action: {kind: "import", method: "POST", url: "/games/import-igdb/" + id + "/"},
    library_action: {kind: "external", method: "POST", url: "/upcoming/igdb/" + id + "/add/", token},
});
const local = (id, status = null) => fixture(id, {
    game_id: id + 10, library_status: status,
    details_action: {kind: "local", method: "GET", url: "/games/" + (id + 10) + "/"},
    library_action: {kind: "local", method: "POST", url: "/games/" + (id + 10) + "/add-to-library/"},
});
const catalog = (items, fields = {}) => response({
    items, total: items.length, catalog_version: "version-1", available_filters: availableFilters,
    pagination: {has_more: false, next_page: null}, cache: {freshness: "fresh"}, ...fields,
});
const more = next => ({pagination: {has_more: true, next_page: next}});
const range = (start, end) => Array.from({length: end - start + 1}, (_, index) => fixture(index + start));

function setup(replies, {preview = false, hasObserver = true, path = "/upcoming/"} = {}) {
    const root = new Element();
    root.dataset = {url: "/upcoming/data/", loginUrl: "/login/", mode: preview ? "preview" : ""};
    const find = name => root.nodes["[data-upcoming-" + name + "]"];
    for (const name of ["grid", "card", "state", "message", "retry", "notice"]) {
        assert.match(resultsMarkup, new RegExp("data-upcoming-" + name + "(?![-\\w])"));
        root.nodes["[data-upcoming-" + name + "]"] = new Element();
    }
    root.nodes["[name=csrfmiddlewaretoken]"] = {value: "test-csrf"};
    if (!preview) {
        for (const name of ["form", "more", "count", "clear", "load-more", "sentinel"]) {
            assert.ok((resultsMarkup + pageMarkup).includes("data-upcoming-" + name));
            root.nodes["[data-upcoming-" + name + "]"] = new Element();
        }
        const controls = {};
        for (const [name, current] of Object.entries({q: "", genre: "", platform: "", period: "next_12_months", sort: "date_asc"})) {
            controls[name] = new Element();
            controls[name].name = name;
            controls[name].value = current;
            controls[name].children = [{value: current}];
        }
        find("form").elements = controls;
    }

    const field = (card, name) => card.querySelector("[data-card-" + name + "]");
    const newCard = () => {
        const card = new Element();
        for (const name of ["title", "date", "countdown", "kind", "image", "placeholder", "genres", "platforms", "steam-link",
            "details-link", "details-button", "library-link", "library-button", "library-status",
            "feedback", "message", "sign-in"]) {
            assert.match(resultsMarkup, new RegExp("data-card-" + name + "(?![-\\w])"));
            card.nodes["[data-card-" + name + "]"] = new Element(!["placeholder", "title", "date"].includes(name));
        }
        return card;
    };
    find("card").content = {firstElementChild: {cloneNode: newCard}};

    const calls = [];
    const navigations = [];
    const timers = new Map();
    const events = {};
    let timerId = 0;
    let observer;
    const window = {
        history: {state: null, replaceState: (_, unused, url) => { window.location = new URL(url); }},
        location: new URL(path, "http://testserver/"),
        addEventListener: (name, handler) => { events[name] = handler; },
    };
    const requests = [...replies];
    code.runInNewContext({
        window, URL, URLSearchParams, AbortController,
        document: {querySelector: selector => selector === "[data-upcoming]" ? root : null,
            createElement: () => new Element()},
        setTimeout(fn, delay) { timers.set(++timerId, {fn, delay}); return timerId; },
        clearTimeout(id) { timers.delete(id); },
        IntersectionObserver: hasObserver ? class {
            constructor(callback) { observer = this; this.callback = callback; }
            observe() { this.active = true; }
            disconnect() { this.active = false; }
            fire() { this.callback([{isIntersecting: true}]); }
        } : undefined,
        fetch: async (url, options) => {
            window.location.assign = destination => { navigations.push(destination); };
            calls.push({url: new URL(url), options});
            assert.ok(requests.length, "Unexpected fetch " + url);
            const reply = requests.shift();
            return typeof reply === "function" ? reply() : reply;
        },
    });
    return {
        find, calls, observer, navigations, window, events, field, timers,
        cards: () => find("grid").children,
        change(name, value) {
            const form = find("form");
            form.elements[name].value = value;
            return name === "q" ? form.elements.q.fire("input") : form.fire("change", {target: form.elements[name]});
        },
        runTimers() {
            for (const {fn, delay} of [...timers.values()]) {
                assert.equal(delay, 250);
                timers.clear();
                fn();
            }
        },
    };
}

test("renders loading, release cards, result counts, and dynamic filter choices", async () => {
    let resolve;
    const pending = new Promise(done => { resolve = done; });
    const first = fixture(1, {
        release: {precision: "YYYYMMDD", display_date: "December 4, 2026", countdown_days: 1, kind: "port"},
    });
    const second = fixture(2, {
        release: {precision: "YYYYMM", display_date: "December 2026", countdown_days: 3,
            kind: "full_release_after_early_access"},
    });
    const ui = setup([pending]);
    assert.equal(ui.find("grid").attributes["aria-busy"], "true");
    assert.match(ui.find("message").textContent, /Loading upcoming/);
    resolve(catalog([first, second]));
    await tick();
    const [card, coarse] = ui.cards();
    assert.equal(ui.field(card, "title").textContent, "Game 1");
    assert.equal(ui.field(card, "date").textContent, "December 4, 2026");
    assert.equal(ui.field(card, "countdown").textContent, "1 day left");
    assert.equal(ui.field(card, "kind").textContent, "New Platform");
    assert.equal(ui.field(coarse, "kind").textContent, "Full Release after Early Access");
    assert.equal(ui.field(coarse, "countdown").hidden, true);
    assert.equal(ui.field(card, "platforms").children[0].textContent, "Windows");
    assert.equal(ui.find("count").textContent, "2 results");
    assert.equal(ui.find("form").elements.period.options.length, 5);
    assert.equal(ui.find("form").elements.sort.options.length, 4);
    assert.equal(ui.find("grid").attributes["aria-busy"], "false");
});

test("loads the Home preview from the shared endpoint and leaves View All in the template", async () => {
    const ui = setup([catalog(range(1, 4), more(2))], {preview: true, path: "/"});
    await tick();
    assert.equal(ui.calls[0].url.searchParams.get("mode"), "preview");
    assert.equal(ui.cards().length, 4);
    assert.equal(ui.observer, undefined);
    assert.match(homeMarkup, /href="{% url 'upcoming' %}">View All Upcoming/);
    assert.match(homeMarkup, /_upcoming_results\.html" with preview=True/);
    assert.match(pageMarkup, /_upcoming_results\.html/);
});

test("restores URL filters, changes sorting from the first page, and clears to defaults", async () => {
    const ui = setup([catalog([fixture(1)], more(2)), catalog([fixture(2)]), catalog([fixture(3)])], {
        path: "/upcoming/?q=moon&genre=Puzzle&platform=48&period=later&sort=title_desc",
    });
    await tick();
    assert.equal(ui.calls[0].url.searchParams.get("platform"), "48");
    assert.equal(ui.find("form").elements.genre.value, "Puzzle");
    assert.equal(ui.find("form").elements.period.value, "later");
    await ui.change("sort", "date_desc");
    assert.equal(ui.calls[1].url.searchParams.get("sort"), "date_desc");
    assert.equal(ui.calls[1].url.searchParams.get("page"), null);
    assert.equal(ui.calls[1].url.searchParams.get("version"), null);
    assert.equal(ui.window.location.searchParams.get("sort"), "date_desc");
    await ui.find("clear").fire("click");
    assert.equal(ui.calls[2].url.search, "");
    assert.equal(ui.window.location.search, "");
    assert.equal(ui.find("form").elements.period.value, "next_12_months");
    assert.equal(ui.field(ui.cards()[0], "title").textContent, "Game 3");
});

test("debounces consecutive searches and ignores an aborted request that still resolves", async () => {
    let finishOld;
    const old = new Promise(resolve => { finishOld = resolve; });
    const ui = setup([old, catalog([fixture(5)])]);
    ui.change("q", "mo");
    ui.change("q", "moon");
    assert.equal(ui.calls[0].options.signal.aborted, true);
    assert.equal(ui.calls.length, 1);
    assert.equal(ui.timers.size, 1);
    ui.runTimers();
    await tick();
    finishOld(catalog([fixture(1)]));
    await tick();
    assert.equal(ui.calls.length, 2);
    assert.equal(ui.calls[1].url.searchParams.get("q"), "moon");
    assert.equal(ui.field(ui.cards()[0], "title").textContent, "Game 5");
    await ui.find("form").fire("submit", {preventDefault() {}});
    assert.equal(ui.calls.length, 2);
});

test("appends versioned 24-card pages, deduplicates, and observes only while more are available", async () => {
    let resolveNext;
    const pending = new Promise(resolve => { resolveNext = resolve; });
    const ui = setup([catalog(range(1, 24), {total: 47, ...more(2)}), pending]);
    await tick();
    assert.equal(ui.cards().length, 24);
    assert.equal(ui.observer.active, true);
    const original = ui.cards()[0];
    ui.observer.fire();
    ui.observer.fire();
    assert.equal(ui.calls.length, 2);
    assert.equal(ui.calls[1].url.searchParams.get("page"), "2");
    assert.equal(ui.calls[1].url.searchParams.get("version"), "version-1");
    resolveNext(catalog(range(24, 47), {total: 47}));
    await tick();
    assert.equal(ui.cards().length, 47);
    assert.equal(ui.cards()[0], original);
    assert.equal(ui.observer.active, false);
});

test("keeps earlier cards and retries precisely the failed page", async () => {
    const ui = setup([catalog(range(1, 24), more(2)), response({}, 503), catalog([fixture(25)])]);
    await tick();
    ui.observer.fire();
    await tick();
    assert.equal(ui.cards().length, 24);
    assert.match(ui.find("message").textContent, /Could not load more/);
    assert.equal(ui.find("retry").hidden, false);
    assert.equal(ui.observer.active, false);
    ui.observer.fire();
    assert.equal(ui.calls.length, 2);
    await ui.find("retry").fire("click");
    assert.equal(ui.calls[2].url.href, ui.calls[1].url.href);
    assert.equal(ui.cards().length, 25);
});

test("restarts after a catalog version conflict without changing the current filters", async () => {
    const ui = setup([
        catalog([fixture(1)], more(2)), response({status: "catalog_changed", restart: true}, 409),
        catalog([fixture(9)], {catalog_version: "version-2"}),
    ], {path: "/upcoming/?platform=6&period=later"});
    await tick();
    ui.observer.fire();
    await tick();
    assert.equal(ui.calls[2].url.searchParams.get("version"), null);
    assert.equal(ui.calls[2].url.searchParams.get("page"), null);
    assert.equal(ui.calls[2].url.searchParams.get("platform"), "6");
    assert.equal(ui.calls[2].url.searchParams.get("period"), "later");
    assert.equal(ui.cards().length, 1);
    assert.equal(ui.field(ui.cards()[0], "title").textContent, "Game 9");
});

test("offers Load More without IntersectionObserver", async () => {
    const ui = setup([catalog([fixture(1)], more(2)), catalog([fixture(2)])], {hasObserver: false});
    await tick();
    assert.equal(ui.find("more").hidden, false);
    await ui.find("load-more").fire("click");
    assert.equal(ui.cards().length, 2);
    assert.equal(ui.find("more").hidden, true);
});

test("renders a recoverable error, an empty result, and cache notices", async () => {
    const ui = setup([response({}, 503), catalog([], {cache: {freshness: "stale"}, limited: true})]);
    await tick();
    assert.equal(ui.find("retry").hidden, false);
    assert.match(ui.find("message").textContent, /Could not load upcoming/);
    await ui.find("retry").fire("click");
    assert.match(ui.find("message").textContent, /No upcoming games match/);
    assert.equal(ui.find("count").textContent, "0 results");
    assert.match(ui.find("notice").textContent, /last available release data/);
    assert.match(ui.find("notice").textContent, /Some IGDB releases may be missing/);
});

test("keeps external text inert, rejects unsafe links, and uses the fallback for missing or broken covers", async () => {
    const injected = '<img src=x onerror="alert(1)">';
    const ui = setup([catalog([
        fixture(1, {title: injected, cover_url: "javascript:alert(1)", genres: [injected],
            details_action: {kind: "igdb", method: "GET", url: "https://evil.invalid/games/wrong"}}),
        fixture(2, {cover_url: "https://images.igdb.com/test.jpg"}),
        fixture(3, {release: {precision: "TBD", display_date: "TBA"}}),
    ])]);
    await tick();
    assert.match(resultsMarkup, /data-card-image loading="lazy"/);
    const [first, second] = ui.cards();
    assert.equal(ui.cards().length, 2);
    assert.equal(ui.field(first, "title").textContent, injected);
    assert.equal(ui.field(first, "genres").textContent, injected);
    assert.equal(ui.field(first, "details-link").hidden, true);
    assert.equal(ui.field(first, "image").src, undefined);
    assert.equal(ui.field(first, "placeholder").hidden, false);
    const image = ui.field(second, "image");
    assert.equal(image.hidden, false);
    assert.equal(ui.field(second, "placeholder").hidden, true);
    image.fire("error");
    assert.equal(image.hidden, true);
    assert.equal(ui.field(second, "placeholder").hidden, false);
});

test("offers public details and sign-in links without performing an import", async () => {
    const ui = setup([catalog([fixture(1), local(2, "completed")])]);
    await tick();
    const [guest, existing] = ui.cards();
    assert.equal(ui.field(guest, "details-link").href, "https://www.igdb.com/games/game-1");
    assert.equal(ui.field(guest, "library-link").href, "http://testserver/login/?next=/upcoming/");
    assert.equal(ui.field(existing, "details-link").href, "http://testserver/games/12/");
    assert.equal(ui.field(existing, "library-status").textContent, "Completed");
    assert.equal(ui.calls.length, 1);
});

test("renders a confirmed Steam Store link separately from details and rejects untrusted store URLs", async () => {
    const title = "A long upcoming game title that should stay readable in the card";
    const ui = setup([catalog([
        fixture(1, {title, steam_store_url: "https://store.steampowered.com/app/201/",
            cover_url: "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/201/header.jpg"}),
        fixture(2, {steam_store_url: "https://store.steampowered.com.evil.invalid/app/201/"}),
        fixture(3, {steam_store_url: "https://store.steampowered.com/redirect?url=https://evil.invalid/"}),
        fixture(4),
    ])]);
    await tick();
    const [first, ...others] = ui.cards();
    assert.equal(ui.field(first, "title").title, title);
    assert.equal(ui.field(first, "steam-link").href, "https://store.steampowered.com/app/201/");
    assert.equal(ui.field(first, "details-link").href, "https://www.igdb.com/games/game-1");
    assert.equal(ui.field(first, "image").hidden, false);
    assert.ok(others.every(card => ui.field(card, "steam-link").hidden && !ui.field(card, "steam-link").href));
    assert.equal(ui.calls.length, 1);
});

test("uses the CSRF protected import on click and prevents a second import", async () => {
    let finish;
    const pending = new Promise(resolve => { finish = resolve; });
    const ui = setup([catalog([external(1)]), pending]);
    await tick();
    const button = ui.field(ui.cards()[0], "details-button");
    assert.equal(ui.calls.length, 1);
    const opening = button.fire("click");
    await button.fire("click");
    assert.equal(ui.calls[1].url.pathname, "/games/import-igdb/1/");
    assert.equal(ui.calls[1].options.method, "POST");
    assert.equal(ui.calls[1].options.headers["X-CSRFToken"], "test-csrf");
    assert.equal(button.textContent, "Opening…");
    assert.equal(button.disabled, true);
    assert.equal(ui.calls.length, 2);
    finish(response({success: true, url: "/games/88/"}));
    await opening;
    assert.deepEqual(ui.navigations, ["http://testserver/games/88/"]);
});

test("adds an external game in place and presents the returned local details link", async () => {
    const ui = setup([catalog([external(1)]),
        response({success: true, created: true, library_status: "plan_to_play", details_url: "/games/9/"})]);
    await tick();
    const card = ui.cards()[0];
    const button = ui.field(card, "library-button");
    await button.fire("click");
    assert.equal(ui.calls[1].options.body.get("token"), "example-token");
    assert.equal(ui.calls[1].options.headers["X-CSRFToken"], "test-csrf");
    assert.equal(ui.cards()[0], card);
    assert.equal(ui.field(card, "library-status").textContent, "Plan to Play");
    assert.equal(ui.field(card, "details-link").href, "http://testserver/games/9/");
    assert.equal(ui.field(card, "details-button").hidden, true);
    assert.equal(button.hidden, true);
    assert.equal(ui.calls.length, 2);
});

test("uses the actual status returned by a retried local add", async () => {
    const ui = setup([catalog([local(1)]), response({}, 503),
        response({success: true, created: false, library_status: "playing"})]);
    await tick();
    const card = ui.cards()[0];
    const button = ui.field(card, "library-button");
    await button.fire("click");
    assert.equal(button.hidden, false);
    assert.equal(button.disabled, false);
    assert.match(ui.field(card, "message").textContent, /Could not add/);
    await button.fire("click");
    assert.equal(ui.calls[2].options.headers["X-Requested-With"], "XMLHttpRequest");
    assert.equal(ui.field(card, "library-status").textContent, "Playing");
    assert.equal(ui.cards()[0], card);
});

test("renews an expired token by IGDB ID with current filters and retries once", async () => {
    const ui = setup([
        catalog([external(42)]), response({code: "token_expired"}, 403),
        catalog([external(42, "refreshed-token")], {catalog_version: "version-2"}),
        response({success: true, created: true, library_status: "plan_to_play", details_url: "/games/9/"}),
    ], {path: "/upcoming/?platform=6&period=later"});
    await tick();
    const card = ui.cards()[0];
    await ui.field(card, "library-button").fire("click");
    assert.equal(ui.calls[2].url.searchParams.get("igdb_id"), "42");
    assert.equal(ui.calls[2].url.searchParams.get("version"), null);
    assert.equal(ui.calls[2].url.searchParams.get("platform"), "6");
    assert.equal(ui.calls[2].url.searchParams.get("period"), "later");
    assert.equal(ui.calls[3].options.body.get("token"), "refreshed-token");
    assert.equal(ui.cards()[0], card);
    assert.equal(ui.field(card, "library-status").textContent, "Plan to Play");
    assert.equal(ui.calls.length, 4);
});

test("stops on an expired session and supplies a local return link", async () => {
    const ui = setup([catalog([local(1)]), response(null, 0, {type: "opaqueredirect"})],
        {path: "/upcoming/?genre=Adventure"});
    await tick();
    const card = ui.cards()[0];
    const button = ui.field(card, "library-button");
    await button.fire("click");
    assert.equal(button.hidden, true);
    assert.match(ui.field(card, "message").textContent, /session expired/);
    assert.equal(new URL(ui.field(card, "sign-in").href).searchParams.get("next"), "/upcoming/?genre=Adventure");
    assert.equal(ui.cards()[0], card);
});
