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
        this.dataset = {};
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
const monthOptions = (year, month) => Array.from({length: 25}, (_, offset) => {
    const date = new Date(Date.UTC(year, month - 1 + offset, 1));
    return {
        value: date.toISOString().slice(0, 7),
        label: date.toLocaleDateString("en", {month: "long", year: "numeric", timeZone: "UTC"}),
    };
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
        {value: "most_anticipated", label: "Most Anticipated"},
    ],
    months: monthOptions(2026, 12),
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

function setup(replies, {preview = false, hasObserver = true, path = "/upcoming/", months = availableFilters.months, demo = false} = {}) {
    const root = new Element();
    const announced = path.includes("mode=announced");
    root.dataset = {url: "/upcoming/data/", loginUrl: "/login/", mode: preview ? "preview" : ""};
    if (announced) root.dataset.mode = "announced";
    if (demo) root.dataset.simulatedInterest = "true";
    const find = name => root.nodes["[data-upcoming-" + name + "]"];
    for (const name of ["grid", "card", "state", "message", "retry", "notice"]) {
        assert.match(resultsMarkup, new RegExp("data-upcoming-" + name + "(?![-\\w])"));
        root.nodes["[data-upcoming-" + name + "]"] = new Element();
    }
    root.nodes["[name=csrfmiddlewaretoken]"] = {value: "test-csrf"};
    if (preview) {
        assert.match(homeMarkup, /data-upcoming-coverage/);
        root.nodes["[data-upcoming-coverage]"] = new Element(true);
    }
    if (!preview) {
        for (const name of ["form", "more", "count", "clear", "load-more", "sentinel", "custom-period", "period-hint"]) {
            assert.ok((resultsMarkup + pageMarkup).includes("data-upcoming-" + name));
            root.nodes["[data-upcoming-" + name + "]"] = new Element();
        }
        assert.match(pageMarkup, /json_script:"upcoming-month-options"/);
        root.nodes["#upcoming-month-options"] = {textContent: JSON.stringify(months)};
        const controls = {};
        for (const [name, current] of Object.entries({
            q: "", genre: "", platform: "", period: "next_12_months", sort: "date_asc", month: "", year: "",
        })) {
            controls[name] = new Element();
            controls[name].name = name;
            controls[name].value = current;
            controls[name].children = [{value: current}];
        }
        controls.period.children = [...availableFilters.periods, {value: "custom", label: "Custom Period"}];
        if (announced) {
            delete controls.period;
            delete controls.month;
            delete controls.year;
            controls.sort.value = "title_asc";
            controls.sort.children = availableFilters.sorts.filter(item => item.value.startsWith("title_"));
        }
        find("form").elements = controls;
    }

    const field = (card, name) => card.querySelector("[data-card-" + name + "]");
    const newCard = () => {
        const card = new Element();
        for (const name of ["title", "date", "date-scope", "countdown", "kind", "image", "placeholder",
            "genres", "platforms", "steam-link",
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
    let now = Date.now();
    let observer;
    const window = {
        history: {state: null, replaceState: (_, unused, url) => { window.location = new URL(url); }},
        location: new URL(path, "http://testserver/"),
        addEventListener: (name, handler) => { events[name] = handler; },
    };
    const requests = [...replies];
    code.runInNewContext({
        window, URL, URLSearchParams, AbortController, AbortSignal,
        Date: class extends Date { static now() { return now; } },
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
        advanceRetry(ms) {
            now += ms;
            for (const [id, timer] of [...timers]) {
                if (timer.delay !== 1000) continue;
                timers.delete(id);
                timer.fn();
            }
        },
        change(name, value) {
            const form = find("form");
            const control = form.elements[name];
            control.value = name === "q" || control.options.some(option => option.value === value) ? value : "";
            return name === "q" ? control.fire("input") : form.fire("change", {target: control});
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

test("announced cards keep undated results separate through filters, pagination and Plan to Play", async () => {
    const entry = id => ({...external(id), release: {precision: "TBD", display_date: "Release Date TBA"}});
    const ui = setup([
        catalog([entry(1), fixture(9)], more(2)), catalog([entry(1), entry(2)]),
        catalog([entry(3)]), catalog([entry(1)]),
        response({success: true, created: true, library_status: "plan_to_play", details_url: "/games/1/"}),
    ], {path: "/upcoming/?mode=announced"});
    await tick();
    assert.equal(ui.cards().length, 1);
    assert.equal(ui.field(ui.cards()[0], "date").textContent, "Release Date TBA");
    assert.ok(ui.field(ui.cards()[0], "countdown").hidden);
    ui.observer.fire();
    await tick();
    assert.equal(ui.cards().length, 2);
    await ui.change("genre", "Puzzle");
    assert.equal(ui.calls[2].url.searchParams.get("genre"), "Puzzle");
    await ui.find("clear").fire("click");
    for (const {url} of ui.calls) {
        assert.equal(url.searchParams.get("mode"), "announced");
        assert.equal(url.searchParams.has("period"), false);
    }
    assert.equal(ui.window.location.search, "?mode=announced");
    const button = ui.field(ui.cards()[0], "library-button");
    assert.equal(button.textContent, "Plan to Play");
    await button.fire("click");
    assert.equal(ui.calls[4].options.method, "POST");
    assert.equal(ui.calls[4].options.body.get("token"), "example-token");
    assert.equal(ui.field(ui.cards()[0], "library-status").textContent, "Plan to Play");
});

test("honors Retry-After while preserving earlier pages and retries the same cursor", async () => {
    const ui = setup([
        catalog([fixture(1)], more(2)),
        response({}, 503, {headers: new Headers({"Retry-After": "15"})}),
        catalog([fixture(2)]),
    ]);
    await tick();
    ui.observer.fire();
    await tick();
    assert.equal(ui.find("retry").textContent, "Try again in 15s");
    assert.equal(ui.find("retry").disabled, true);
    assert.equal(ui.cards().length, 1);
    await ui.find("retry").fire("click");
    assert.equal(ui.calls.length, 2);
    ui.advanceRetry(15000);
    assert.equal(ui.find("retry").disabled, false);
    await ui.find("retry").fire("click");
    assert.equal(ui.calls[2].url.searchParams.get("page"), "2");
    assert.equal(ui.cards().length, 2);
});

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
    assert.equal(ui.find("form").elements.period.options.length, 6);
    assert.equal(ui.find("form").elements.period.options.at(-1).value, "custom");
    assert.equal(ui.find("custom-period").hidden, true);
    assert.equal(ui.find("form").elements.sort.options.length, 5);
    assert.equal(ui.find("grid").attributes["aria-busy"], "false");
});

test("loads the Home preview from the shared endpoint and leaves View All in the template", async () => {
    const ui = setup([catalog(range(1, 4), {limited: true, ...more(2)})], {preview: true, path: "/"});
    await tick();
    assert.equal(ui.calls[0].url.searchParams.get("mode"), "preview");
    assert.equal(ui.cards().length, 4);
    assert.equal(ui.observer, undefined);
    assert.match(ui.find("coverage").textContent, /listings may be incomplete/);
    assert.equal(ui.find("notice").hidden, true);
    assert.match(homeMarkup, /href="{% url 'upcoming' %}">View All Upcoming/);
    assert.match(homeMarkup, /_upcoming_results\.html" with preview=True/);
    assert.match(pageMarkup, /_upcoming_results\.html/);
});

test("keeps Home loading errors, retry and stale warnings visible", async () => {
    const ui = setup([
        response({}, 503),
        catalog(range(1, 4), {limited: true, cache: {freshness: "stale"}}),
    ], {preview: true, path: "/"});
    await tick();
    assert.match(ui.find("message").textContent, /Could not load upcoming games/);
    assert.equal(ui.find("retry").hidden, false);
    assert.equal(ui.find("coverage").hidden, true);
    await ui.find("retry").fire("click");
    assert.equal(ui.find("coverage").hidden, false);
    assert.match(ui.find("notice").textContent, /last available release data/);
    assert.doesNotMatch(ui.find("notice").textContent, /incomplete|may be missing/);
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
    assert.equal(ui.calls[1].url.searchParams.get("version"), "version-1");
    assert.equal(ui.window.location.searchParams.get("sort"), "date_desc");
    await ui.find("clear").fire("click");
    assert.equal(ui.calls[2].url.search, "?version=version-1");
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
    assert.match(ui.find("notice").textContent, /Some upcoming releases may be missing/);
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

test("renders a confirmed Steam button under the other actions and rejects untrusted store URLs", async () => {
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
    assert.equal(ui.field(first, "steam-link").hidden, false);
    assert.match(resultsMarkup, /class="upcoming-button upcoming-steam-button" data-card-steam-link target="_blank"\s+rel="noopener noreferrer"/);
    assert.match(resultsMarkup, /View on Steam\s+<svg class="upcoming-external-icon"/);
    assert.ok(resultsMarkup.indexOf("data-card-steam-link") > resultsMarkup.indexOf("data-card-library-button"));
    assert.equal(ui.field(first, "details-link").href, "https://www.igdb.com/games/game-1");
    assert.equal(ui.field(first, "image").hidden, false);
    assert.ok(others.every(card => ui.field(card, "steam-link").hidden && !ui.field(card, "steam-link").href));
    assert.equal(ui.calls.length, 1);
});

test("the offline demo identifies simulated wishlist interest", async () => {
    const ui = setup([catalog([local(1)]), catalog([local(1)], {has_interest: true})], {demo: true});
    await tick();
    await ui.change("sort", "most_anticipated");
    await tick();
    assert.match(ui.find("notice").textContent, /simulated wishlist interest/);
});

test("restores a specific month, then pins combined sorting, pagination and clear", async () => {
    const ui = setup([
        catalog([fixture(1)]), catalog([fixture(2)], {has_interest: true, ...more(2)}),
        catalog([fixture(3)], {has_interest: true}), catalog([fixture(1)]),
    ], {path: "/upcoming/?month=2027-02&genre=Puzzle&platform=48"});
    await tick();
    const form = ui.find("form");
    assert.equal(form.elements.period.value, "custom");
    assert.equal(form.elements.month.value, "02");
    assert.equal(form.elements.year.value, "2027");
    assert.equal(ui.find("custom-period").hidden, false);
    assert.equal(ui.calls[0].url.searchParams.get("period"), null);
    assert.equal(ui.calls[0].url.searchParams.get("month"), "2027-02");
    await ui.change("sort", "most_anticipated");
    ui.observer.fire();
    await tick();
    for (const index of [1, 2]) {
        const params = ui.calls[index].url.searchParams;
        assert.equal(params.get("month"), "2027-02");
        assert.equal(params.get("platform"), "48");
        assert.equal(params.get("genre"), "Puzzle");
        assert.equal(params.get("sort"), "most_anticipated");
        assert.equal(params.get("version"), "version-1");
    }
    assert.equal(ui.calls[2].url.searchParams.get("page"), "2");
    assert.deepEqual(ui.cards().map(card => ui.field(card, "details-link").href), [
        "https://www.igdb.com/games/game-2", "https://www.igdb.com/games/game-3",
    ]);
    assert.match(ui.find("notice").textContent, /Steam wishlist interest via IGDB/);
    await ui.find("clear").fire("click");
    assert.equal(ui.window.location.search, "");
    assert.equal(ui.calls[3].url.search, "?version=version-1");
    assert.equal(ui.find("custom-period").hidden, true);
    assert.equal(ui.find("custom-period").disabled, true);
    assert.equal(form.elements.month.value, "");
    assert.equal(form.elements.year.value, "");
});

test("offers only eligible years and months and waits for a complete custom selection", async () => {
    const ui = setup([catalog([fixture(1)], more(2)), catalog([fixture(2)]), catalog([fixture(3)]), catalog([fixture(4)])]);
    await tick();
    const {elements} = ui.find("form");
    const values = name => elements[name].options.map(option => option.value);
    await ui.change("period", "custom");
    assert.equal(ui.find("custom-period").hidden, false);
    assert.equal(elements.year.value, "2026");
    assert.deepEqual(values("year"), ["2026", "2027", "2028"]);
    assert.deepEqual(values("month"), ["", "12"]);
    assert.equal(elements.month.value, "");
    assert.match(ui.find("period-hint").textContent, /Choose a month/);
    assert.equal(ui.observer.active, false);
    ui.observer.fire();
    await ui.change("month", "11");
    await ui.find("form").fire("submit", {preventDefault() {}});
    assert.equal(ui.calls.length, 1);
    await ui.change("year", "2027");
    assert.equal(values("month").length, 13);
    assert.equal(elements.month.value, "");
    assert.equal(ui.calls.length, 1);
    await ui.change("month", "01");
    assert.equal(ui.calls[1].url.searchParams.get("month"), "2027-01");
    assert.equal(ui.calls[1].url.searchParams.has("period"), false);
    assert.equal(ui.find("period-hint").hidden, true);
    await ui.change("year", "2026");
    assert.equal(elements.month.value, "");
    assert.equal(ui.calls.length, 2);
    assert.equal(ui.window.location.searchParams.get("month"), "2027-01");
    await ui.change("month", "12");
    assert.equal(ui.calls[2].url.searchParams.get("month"), "2026-12");
    await ui.change("period", "later");
    assert.equal(ui.calls[3].url.searchParams.get("period"), "later");
    assert.equal(ui.window.location.searchParams.has("month"), false);
    assert.equal(ui.find("custom-period").hidden, true);
});

test("ignores expired, future-out-of-range and malformed URL months after New Year", async () => {
    const months = monthOptions(2027, 1);
    const filters = {...availableFilters, months};
    for (const month of ["2026-12", "2029-02", "2027-13", "2027", "0000-02"]) {
        const ui = setup([catalog([fixture(1)], {available_filters: filters})], {
            path: "/upcoming/?period=later&month=" + month,
            months,
        });
        await tick();
        assert.equal(ui.calls.length, 1);
        assert.equal(ui.calls[0].url.searchParams.has("month"), false);
        assert.equal(ui.calls[0].url.searchParams.get("period"), "later");
        assert.equal(ui.window.location.search, "?period=later");
        assert.equal(ui.find("custom-period").hidden, true);
    }
    const ui = setup([catalog([fixture(1)], {available_filters: filters})], {
        path: "/upcoming/?month=2029-01",
        months,
    });
    await tick();
    assert.equal(ui.calls[0].url.searchParams.get("month"), "2029-01");
    const {elements} = ui.find("form");
    assert.equal(elements.year.value, "2029");
    assert.equal(elements.month.value, "01");
    assert.deepEqual(elements.month.options.map(option => option.value), ["", "01"]);
});

test("updates an open page if the first catalog read supplies a new month horizon", async () => {
    const months = monthOptions(2027, 1);
    const filters = {...availableFilters, months};
    const ui = setup([
        catalog([], {available_filters: filters}),
        catalog([fixture(2)], {available_filters: filters}),
    ], {path: "/upcoming/?month=2026-12"});
    await tick();
    assert.equal(ui.calls[0].url.searchParams.get("month"), "2026-12");
    assert.equal(ui.calls[1].url.search, "?version=version-1");
    assert.equal(ui.window.location.search, "");
    assert.equal(ui.find("custom-period").hidden, true);
    assert.equal(ui.cards().length, 1);
});

test("uses IGDB landscape artwork, rejects untrusted images and falls back to the original cover", async () => {
    const coverURL = "https://images.igdb.com/cover.jpg";
    const backgroundURL = "https://images.igdb.com/art.jpg";
    const ui = setup([catalog([
        fixture(1, {
            cover_url: coverURL, background_url: backgroundURL,
            platforms: [{id: 6, name: "Windows"}, {id: 48, name: "PlayStation 4"}],
            release: {precision: "YYYYMMDD", display_date: "December 4, 2026", platform_name: "Windows"},
        }),
        fixture(2, {background_url: "https://images.igdb.com.evil.invalid/art.jpg"}),
    ])]);
    await tick();
    const [first, second] = ui.cards();
    assert.equal(ui.field(first, "date-scope").textContent, "Windows");
    assert.equal(ui.field(second, "image").src, undefined);
    const image = ui.field(first, "image");
    assert.equal(image.src, backgroundURL);
    assert.equal(image.dataset.layout, "landscape");
    image.fire("error");
    assert.equal(image.src, coverURL);
    assert.equal(image.dataset.layout, "cover");
    image.fire("error");
    assert.equal(image.hidden, true);
    assert.equal(ui.field(first, "placeholder").hidden, false);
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

test("checks the catalog after an unknown Add result without sending another POST", async () => {
    const saved = local(19, "playing");
    const ui = setup([
        catalog([external(19)]),
        response(null),
        catalog([saved]),
    ]);
    await tick();
    const [card] = ui.cards();
    await ui.field(card, "library-button").fire("click");
    assert.equal(ui.field(card, "library-status").textContent, "Playing");
    assert.equal(ui.field(card, "details-link").href, "http://testserver/games/29/");
    assert.equal(ui.calls[2].url.searchParams.get("igdb_id"), "19");
    assert.deepEqual(ui.calls.map(call => call.options.method || "GET"), ["GET", "POST", "GET"]);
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
