const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { Script } = require("node:vm");

const template = readFileSync(join(__dirname, "../../games/templates/games/library.html"), "utf8");
const libraryScript = new Script(
    readFileSync(join(__dirname, "../../games/static/games/js/library.js"), "utf8"),
    { filename: "library.js" }
);

class TestElement {
    constructor() {
        this.children = [];
        this.dataset = {};
        this.attributes = {};
        this.listeners = {};
        this.value = "";
        this.hidden = false;
        this.disabled = false;
        const classes = new Set();
        this.classList = {
            add: name => classes.add(name),
            toggle: (name, enabled) => enabled ? classes.add(name) : classes.delete(name)
        };
    }

    set textContent(text) {
        this.text = String(text);
    }

    get textContent() {
        return this.text || "";
    }

    get childElementCount() {
        return this.children.length;
    }

    get selectedOptions() {
        return this.children.filter(option => option.value === this.value);
    }

    setAttribute(name, value) {
        this.attributes[name] = String(value);
    }

    addEventListener(event, callback) {
        (this.listeners[event] ??= []).push(callback);
    }

    async dispatch(event) {
        if (this.disabled) return;
        for (const callback of this.listeners[event] || []) await callback({ target: this });
    }

    appendChild(child) {
        this.children.push(child);
    }

    append(...children) {
        this.children.push(...children);
    }

    replaceChildren(...children) {
        this.children = children;
    }

    focus() {}
}

function findElement(element, matches) {
    if (matches(element)) return element;
    for (const child of element.children) {
        const match = findElement(child, matches);
        if (match) return match;
    }
}

function game(title, fields = {}) {
    return {
        title,
        genre: "Unknown",
        status: "plan_to_play",
        status_display: "Plan to Play",
        is_on_steam: false,
        playtime_minutes: null,
        added_at: null,
        ...fields,
    };
}

function numberedGames(count, fields) {
    return Array.from({ length: count }, (_, index) => game(`Game ${index + 1}`, fields));
}

async function loadLibrary(games, writeGame, { failInitialLoad = false, path = "/library/" } = {}) {
    const elements = Object.fromEntries(
        [...template.matchAll(/\bid="([^"]+)"/g)].map(([, id]) => [id, new TestElement()])
    );
    for (const id of ["libraryGenre", "librarySort"]) {
        const select = new RegExp(`<select id="${id}">\\s*<option value="([^"]*)"`);
        elements[id].value = template.match(select)[1];
    }

    const statusButtons = new Map(
        [...template.matchAll(/<button\b[^>]*data-filter="([^"]+)"/g)].map(([, status]) => {
            const button = new TestElement();
            button.dataset.filter = status;
            return [status, button];
        })
    );
    elements.libraryApp.dataset = { apiUrl: "/library/data/", gamesUrl: "/games/" };

    const document = new TestElement();
    document.getElementById = id => elements[id];
    document.querySelector = () => ({ value: "test-csrf" });
    document.querySelectorAll = () => [...statusButtons.values()];
    document.createElement = () => new TestElement();

    let observer;
    class IntersectionObserver {
        constructor(callback) {
            this.callback = callback;
            this.target = null;
            observer = this;
        }

        observe(target) {
            this.target = target;
            this.wasIntersecting = null;
        }

        disconnect() {
            this.target = null;
        }

        takeRecords() {
            return [];
        }

        intersect(isIntersecting = true) {
            if (!this.target || this.wasIntersecting === isIntersecting) return;
            this.wasIntersecting = isIntersecting;
            this.callback([{ target: this.target, isIntersecting }]);
        }
    }

    const restoredScrollPositions = [];
    const window = Object.assign(new TestElement(), {
        scrollX: 0,
        scrollY: 0,
        location: new URL(path, "https://example.test"),
        scrollTo({ left, top }) {
            restoredScrollPositions.push(top);
            this.scrollX = left;
            this.scrollY = top;
        }
    });
    const addresses = [window.location.href];
    let historyIndex = 0;
    window.history = {
        state: null,
        pushState(state, title, url) {
            addresses.splice(++historyIndex, addresses.length, String(url));
            window.location = new URL(addresses[historyIndex]);
        },
        replaceState(state, title, url) {
            addresses[historyIndex] = String(url);
            window.location = new URL(addresses[historyIndex]);
        }
    };
    const travel = async step => {
        historyIndex += step;
        window.location = new URL(addresses[historyIndex]);
        await window.dispatch("popstate");
    };
    const requests = [];
    const statusChoices = [
        { value: "playing", label: "Playing" },
        { value: "completed", label: "Completed" }
    ];
    const fetch = async (url, options) => {
        requests.push([options.method || "GET", url]);
        if (options.method === "POST") {
            assert.equal(options.headers["X-CSRFToken"], "test-csrf");
            return { ok: true, json: async () => writeGame(url, new URLSearchParams(options.body)) };
        }
        assert.equal(url, elements.libraryApp.dataset.apiUrl);
        if (failInitialLoad && requests.length === 1) return { ok: false };
        return { ok: true, json: async () => ({ games, status_choices: statusChoices }) };
    };

    libraryScript.runInNewContext({
        document, window, IntersectionObserver, fetch, URL, URLSearchParams, AbortSignal,
        console: {
            error(error) {
                if (!failInitialLoad || requests.length !== 1) throw error;
                assert.equal(error.message, "Unable to load library");
            }
        },
    });
    await document.dispatch("DOMContentLoaded");

    const cardTitles = () => elements.libraryGrid.children
        .filter(card => card.className === "library-card")
        .map(card => findElement(card, node => node.className === "library-card-title").textContent);
    const highlightTitles = id => elements[id].children.map(row =>
        findElement(row, node => node.className === "library-highlight-name").textContent
    );
    const change = (id, value, event = "change") => {
        elements[id].value = value;
        return elements[id].dispatch(event);
    };
    return {
        elements, statusButtons, observer, cardTitles, highlightTitles, change,
        window, restoredScrollPositions, requests, travel, addresses,
    };
}

test("restores every section from its URL and defaults safely for invalid or missing status", async () => {
    const sections = [...template.matchAll(/<button\b[^>]*data-filter="([^"]+)"/g)]
        .map(([, status]) => status).filter(status => status !== "all");
    const games = sections.map(status => game(status, {status: status === "not_added" ? null : status}));
    for (const status of [null, "unknown", ...sections]) {
        const path = status === null ? "/library/" : "/library/?status=" + status;
        const {window, statusButtons, cardTitles, requests} = await loadLibrary(games, undefined, {path});
        const valid = sections.includes(status);
        assert.deepEqual(cardTitles(), valid ? [status] : sections.toSorted());
        assert.equal(window.location.searchParams.get("status"), valid ? status : null);
        assert.deepEqual([...statusButtons].filter(([, button]) => button.attributes["aria-pressed"] === "true")
            .map(([value]) => value), [valid ? status : "all"]);
        assert.deepEqual(requests, [["GET", "/library/data/"]]);
    }
});

test("history restores section and cards without a new fetch and preserves other URL parameters", async () => {
    const library = await loadLibrary([
        game("Planned"), game("Active", {status: "playing"}),
    ], undefined, {path: "/library/?source=home#libraryApp"});
    const {window, statusButtons, requests, cardTitles, travel, addresses} = library;
    await statusButtons.get("plan_to_play").dispatch("click");
    assert.equal(window.location.searchParams.get("status"), "plan_to_play");
    const reopened = await loadLibrary([game("Planned")], undefined, {path: window.location.href});
    assert.deepEqual(reopened.cardTitles(), ["Planned"]);
    await statusButtons.get("playing").dispatch("click");
    await statusButtons.get("playing").dispatch("click");
    assert.equal(addresses.length, 3);
    await travel(-1);
    assert.deepEqual(cardTitles(), ["Planned"]);
    assert.equal(statusButtons.get("plan_to_play").attributes["aria-pressed"], "true");
    await travel(1);
    assert.deepEqual(cardTitles(), ["Active"]);
    assert.equal(statusButtons.get("playing").attributes["aria-pressed"], "true");
    assert.equal(window.location.searchParams.get("status"), "playing");
    assert.equal(window.location.searchParams.get("source"), "home");
    assert.equal(window.location.hash, "#libraryApp");
    assert.deepEqual(requests, [["GET", "/library/data/"]]);
});

test("labels known Steam products without adding requests or replacing library status", async () => {
    const { elements, requests } = await loadLibrary([
        game("Demo title", { is_on_steam: true, product_type_label: "Demo" }),
        game("Full game", { is_on_steam: true, product_type_label: "" }),
    ]);
    const cards = elements.libraryGrid.children.filter(card => card.className === "library-card");
    const label = card => findElement(card, node => node.className === "library-product-type");
    assert.equal(label(cards[0]).textContent, "Demo");
    assert.equal(label(cards[1]), undefined);
    assert.equal(findElement(cards[0], node => node.className === "library-status").textContent, "Plan to Play");
    assert.deepEqual(requests, [["GET", "/library/data/"]]);
});

test("combines status, title and every real genre, then clears filters", async () => {
    const { elements, statusButtons, cardTitles, change } = await loadLibrary([
        game("Cosmic Voyage", { genre: "Strategy, RPG", status: null }),
        game("Cosmic Map", { genre: "rpg", status: "playing" }),
        game("Cosmic Drift", { genre: "Racing", status: null }),
        game("Forest RPG", { genre: "RPG", status: null }),
        game("Missing Genre"),
        game("Steam Game", { genre: "Steam Game", status: null }),
    ]);
    assert.deepEqual(
        elements.libraryGenre.children.map(option => option.value), ["", "racing", "rpg", "strategy"]
    );

    await change("librarySearch", "  COSMIC  ", "input");
    await statusButtons.get("not_added").dispatch("click");
    await change("libraryGenre", "rpg");
    assert.deepEqual(cardTitles(), ["Cosmic Voyage"]);
    assert.equal(elements.libraryResultCount.textContent, "1 game found");
    assert.equal(statusButtons.get("not_added").attributes["aria-pressed"], "true");
    assert.equal(elements.totalGames.textContent, "6");
    assert.equal(elements.playingGames.textContent, "1");

    await change("librarySearch", "No Match", "input");
    assert.equal(elements.libraryResultCount.textContent, "0 games found");
    assert.equal(elements.libraryNoResults.hidden, false);

    await elements.libraryClearFilters.dispatch("click");
    assert.equal(elements.librarySearch.value, "");
    assert.equal(elements.libraryGenre.value, "");
    assert.equal(statusButtons.get("all").attributes["aria-pressed"], "true");
    assert.equal(elements.libraryClearFilters.disabled, true);
    assert.equal(elements.libraryNoResults.hidden, true);
    assert.equal(elements.libraryResultCount.textContent, "6 games found");
});

test("filters the unified library by source while preserving overlap and status", async () => {
    const {elements, cardTitles, change, statusButtons} = await loadLibrary([
        game("GameHub only", {status: "playing"}),
        game("Both sources", {is_on_steam: true, status: "completed"}),
        game("Steam only", {is_on_steam: true, status: null}),
    ]);
    await change("librarySource", "steam");
    assert.deepEqual(cardTitles(), ["Both sources", "Steam only"]);
    await statusButtons.get("not_added").dispatch("click");
    assert.deepEqual(cardTitles(), ["Steam only"]);
    await elements.libraryClearFilters.dispatch("click");
    assert.equal(elements.librarySource.value, "all");
    await change("librarySource", "gamehub");
    assert.deepEqual(cardTitles(), ["Both sources", "GameHub only"]);
});

test("sorts by title and playtime with unknown values last in both directions", async () => {
    const { cardTitles, change } = await loadLibrary([
        game("Zulu"),
        game("Alpha", { is_on_steam: true, playtime_minutes: 0 }),
        game("Delta", { is_on_steam: true, playtime_minutes: 120 }),
        game("Beta", { is_on_steam: true, playtime_minutes: 15 }),
        game("Echo", { is_on_steam: true }),
    ]);
    assert.deepEqual(cardTitles(), ["Alpha", "Beta", "Delta", "Echo", "Zulu"]);
    await change("librarySort", "title_desc");
    assert.deepEqual(cardTitles(), ["Zulu", "Echo", "Delta", "Beta", "Alpha"]);
    await change("librarySort", "most_played");
    assert.deepEqual(cardTitles(), ["Delta", "Beta", "Alpha", "Echo", "Zulu"]);
    await change("librarySort", "least_played");
    assert.deepEqual(cardTitles(), ["Alpha", "Beta", "Delta", "Echo", "Zulu"]);
});

test("appends all 109 games in order without replacing cards or requesting more data", async () => {
    const games = numberedGames(109, { image: "/cover.jpg" });
    const { elements, observer, cardTitles, requests, window } = await loadLibrary(games);
    const initialCards = elements.libraryGrid.children.slice();
    assert.equal(initialCards.length, 24);
    assert.equal(observer.target, elements.libraryScrollSentinel);
    observer.intersect(false);
    assert.equal(cardTitles().length, 24);

    for (const count of [48, 72, 96, 109]) {
        observer.intersect();
        assert.deepEqual(cardTitles(), games.slice(0, count).map(game => game.title));
        assert.equal(elements.libraryResultCount.textContent, "109 games found");
    }
    assert.equal(observer.target, null);
    observer.intersect();
    assert.equal(cardTitles().length, 109);
    initialCards.forEach((card, index) => assert.equal(elements.libraryGrid.children[index], card));
    const lastCard = elements.libraryGrid.children.at(-1);
    const image = findElement(lastCard, node => node.src === "/cover.jpg");
    assert.equal(image.loading, "lazy");
    assert.equal(window.location.href, "https://example.test/library/");
    assert.deepEqual(requests, [["GET", "/library/data/"]]);
});

test("restarts at 24 after search, status, genre, sorting and clear changes", async () => {
    const games = numberedGames(60, { genre: "RPG", status: "playing" });
    const { elements, observer, statusButtons, cardTitles, change } = await loadLibrary(games);
    const actions = [
        () => change("librarySearch", "Game", "input"),
        () => statusButtons.get("playing").dispatch("click"),
        () => change("libraryGenre", "rpg"),
        () => change("librarySort", "title_desc"),
        () => elements.libraryClearFilters.dispatch("click"),
    ];
    for (const action of actions) {
        observer.intersect();
        assert.equal(cardTitles().length, 48);
        await action();
        assert.equal(cardTitles().length, 24);
        assert.equal(elements.libraryResultCount.textContent, "60 games found");
    }
    observer.intersect();
    assert.deepEqual(cardTitles(), games.slice().reverse().slice(0, 48).map(game => game.title));
    assert.equal(elements.totalGames.textContent, "60");
});

test("shows highlights from the full library using only known dates and positive Steam time", async () => {
    const games = Array.from({ length: 30 }, (_, index) => game(`Filler ${index + 1}`));
    games.push(
        game("Latest Added", { added_at: "2026-11-24T12:00:00Z", image: "/recent.jpg" }),
        game("Older Added", { added_at: "2026-11-22T12:00:00Z" }),
        game("Z Most Played", {
            is_on_steam: true, playtime_minutes: 180, playtime_display: "3 hours", image: "/played.jpg"
        }),
        game("Z Second Played", {
            is_on_steam: true, playtime_minutes: 120, playtime_display: "2 hours",
            added_at: "2026-11-23T12:00:00Z"
        }),
        game("Z Third Played", { is_on_steam: true, playtime_minutes: 60, playtime_display: "1 hour" }),
        game("Z Fourth Played", { is_on_steam: true, playtime_minutes: 30, playtime_display: "30 min" }),
        game("Zero Playtime", { is_on_steam: true, playtime_minutes: 0 }),
        game("Missing Playtime", { is_on_steam: true, updated_at: "2026-11-25T12:00:00Z" }),
        game("Oldest Added", { added_at: "2026-11-21T12:00:00Z" })
    );
    const { elements, cardTitles, highlightTitles, change } = await loadLibrary(games);
    assert.equal(cardTitles().includes("Z Most Played"), false);
    await change("librarySearch", "Filler", "input");
    assert.deepEqual(
        highlightTitles("libraryMostPlayed"), ["Z Most Played", "Z Second Played", "Z Third Played"]
    );
    assert.deepEqual(
        highlightTitles("libraryRecentlyAdded"), ["Latest Added", "Z Second Played", "Older Added"]
    );
    const ranks = elements.libraryMostPlayed.children.map(row =>
        findElement(row, node => node.className === "library-highlight-rank").textContent
    );
    assert.deepEqual(ranks, ["1", "2", "3"]);
    for (const [list, image] of [[elements.libraryMostPlayed, "/played.jpg"], [elements.libraryRecentlyAdded, "/recent.jpg"]]) {
        assert.equal(findElement(list.children[0], node => node.src === image).loading, "lazy");
    }
    assert.equal(elements.totalPlaytime.textContent, "6.5h");
});

test("opens the themed error state and loads the library on retry", async () => {
    const { elements, cardTitles, requests } = await loadLibrary(
        [game("Retry Game")], undefined, { failInitialLoad: true }
    );
    assert.equal(elements.libraryError.hidden, false);
    assert.equal(elements.libraryLoading.hidden, true);
    assert.deepEqual(cardTitles(), []);

    await elements.libraryRetry.dispatch("click");
    assert.equal(elements.libraryError.hidden, true);
    assert.equal(elements.libraryLoading.hidden, true);
    assert.deepEqual(cardTitles(), ["Retry Game"]);
    assert.deepEqual(requests, [["GET", "/library/data/"], ["GET", "/library/data/"]]);
});

test("skips missing and invalid dates in Recently Added while keeping their cards", async () => {
    const { cardTitles, highlightTitles, requests } = await loadLibrary([
        game("Undated"),
        game("Invalid date", { added_at: "not a date" }),
        game("Numeric date", { added_at: 4 }),
        game("Partial date", { added_at: "2026" }),
        game("Known date", { added_at: "2026-11-24T12:00:00Z" }),
    ]);

    assert.deepEqual(highlightTitles("libraryRecentlyAdded"), ["Known date"]);
    assert.deepEqual(cardTitles(), ["Invalid date", "Known date", "Numeric date", "Partial date", "Undated"]);
    assert.deepEqual(requests, [["GET", "/library/data/"]]);
});

test("uses the title and game ID to break ties in Recently Added", async () => {
    const added_at = "2026-11-24T12:00:00Z";
    const games = [
        game("Zeta", { id: 1, details_url: "/games/1/", added_at }),
        game("Alpha", { id: 7, details_url: "/games/7/", added_at }),
        game("Alpha", { id: 4, details_url: "/games/4/", added_at }),
        game("Beta", { id: 5, details_url: "/games/5/", added_at: "2026-11-24T14:00:00+02:00" }),
    ];

    for (const order of [games, [...games].reverse()]) {
        const { elements } = await loadLibrary(order);
        const links = elements.libraryRecentlyAdded.children.map(row =>
            findElement(row, node => node.className === "library-highlight-game").href
        );
        assert.deepEqual(links, ["/games/4/", "/games/7/", "/games/5/"]);
    }
});

test("shows empty highlights and keeps a known zero distinct from unavailable time", async () => {
    const unknown = game("Missing Playtime", { is_on_steam: true });
    const allUnknown = await loadLibrary([unknown]);
    assert.equal(allUnknown.elements.totalPlaytime.textContent, "Unavailable");
    assert.equal(allUnknown.elements.libraryMostPlayedEmpty.hidden, false);
    assert.equal(allUnknown.elements.libraryRecentlyAddedEmpty.hidden, false);

    const knownZero = game("Never Played", { is_on_steam: true, playtime_minutes: 0 });
    const { elements, highlightTitles } = await loadLibrary([unknown, knownZero]);
    assert.equal(elements.totalPlaytime.textContent, "0h");
    assert.deepEqual(highlightTitles("libraryMostPlayed"), []);
});

test("adding a Steam game keeps filters, sorting and shown count and refreshes highlights", async () => {
    const games = numberedGames(51, {
        genre: "RPG",
        status: null,
        status_display: "Not Added",
        is_on_steam: true
    });
    games[50].add_to_library_url = "/steam/add/";
    const library = await loadLibrary(games, url => {
        assert.equal(url, "/steam/add/");
        games[50] = game("Game 51", {
            genre: "RPG",
            is_on_steam: true,
            details_url: "/games/1/",
            added_at: "2026-11-24T12:00:00Z"
        });
        return { success: true };
    });
    const {
        elements, statusButtons, observer, cardTitles, highlightTitles, change,
        window, restoredScrollPositions, requests,
    } = library;

    await change("librarySearch", "Game", "input");
    await change("libraryGenre", "rpg");
    await change("librarySort", "title_desc");
    await statusButtons.get("not_added").dispatch("click");
    observer.intersect();
    assert.equal(cardTitles().length, 48);
    window.scrollY = 1240;

    const add = findElement(elements.libraryGrid, node => node.textContent === "+ Add to GameHub");
    await add.dispatch("click");
    assert.equal(cardTitles().length, 48);
    assert.equal(cardTitles()[0], "Game 50");
    assert.equal(elements.librarySearch.value, "Game");
    assert.equal(elements.libraryGenre.value, "rpg");
    assert.equal(elements.librarySort.value, "title_desc");
    assert.equal(statusButtons.get("not_added").attributes["aria-pressed"], "true");
    assert.equal(elements.libraryResultCount.textContent, "50 games found");
    assert.equal(elements.totalGames.textContent, "51");
    assert.deepEqual(highlightTitles("libraryRecentlyAdded"), ["Game 51"]);
    assert.deepEqual(restoredScrollPositions, [1240]);
    assert.deepEqual(requests, [
        ["GET", "/library/data/"], ["POST", "/steam/add/"], ["GET", "/library/data/"]
    ]);

    await elements.libraryClearFilters.dispatch("click");
    assert.equal(cardTitles().length, 24);
    const details = findElement(elements.libraryGrid, node => node.textContent === "View Details");
    assert.equal(details.href, "/games/1/");
});

test("removal keeps available cards visible and stops observing when no matches remain to append", async () => {
    const games = numberedGames(48);
    games.push(game("Last Game", {
        remove_url: "/library/remove/",
        added_at: "2026-11-24T12:00:00Z"
    }));
    const library = await loadLibrary(games, url => {
        assert.equal(url, "/library/remove/");
        games.pop();
        return { success: true };
    });
    const { elements, observer, cardTitles, highlightTitles, window, restoredScrollPositions } = library;

    observer.intersect();
    observer.intersect();
    assert.equal(cardTitles().length, 49);
    assert.equal(cardTitles().at(-1), "Last Game");
    assert.deepEqual(highlightTitles("libraryRecentlyAdded"), ["Last Game"]);
    window.scrollY = 2080;
    const remove = findElement(
        elements.libraryGrid, node => node.textContent === "Remove from Library"
    );
    await remove.dispatch("click");
    await elements.libraryRemoveConfirm.dispatch("click");

    assert.deepEqual(cardTitles(), games.map(game => game.title));
    assert.equal(observer.target, null);
    assert.equal(elements.libraryResultCount.textContent, "48 games found");
    assert.equal(elements.libraryRecentlyAddedEmpty.hidden, false);
    assert.equal(elements.libraryRemoveModal.hidden, true);
    assert.deepEqual(restoredScrollPositions, [2080]);
});

test("removing the last game of the active genre keeps that filter until it changes", async () => {
    const games = [
        game("Adventure Game", { genre: "Adventure" }),
        game("RPG Game", { genre: "RPG", remove_url: "/library/remove-rpg/" })
    ];
    const { elements, cardTitles, change, observer } = await loadLibrary(games, url => {
        assert.equal(url, "/library/remove-rpg/");
        games.pop();
        return { success: true };
    });

    await change("libraryGenre", "rpg");
    const remove = findElement(elements.libraryGrid, node => node.textContent === "Remove from Library");
    await remove.dispatch("click");
    await elements.libraryRemoveConfirm.dispatch("click");
    assert.equal(elements.libraryGenre.value, "rpg");
    assert.equal(elements.libraryResultCount.textContent, "0 games found");
    assert.equal(elements.libraryNoResults.hidden, false);
    assert.deepEqual(cardTitles(), []);
    assert.equal(observer.target, null);

    await change("libraryGenre", "adventure");
    assert.deepEqual(elements.libraryGenre.children.map(option => option.value), ["", "adventure"]);
    assert.deepEqual(cardTitles(), ["Adventure Game"]);
});

test("editing status preserves the filters, shown count and scroll without refetching", async () => {
    const games = numberedGames(51, { status: "playing", status_display: "Playing", genre: "RPG" });
    games.forEach((entry, index) => { entry.id = index + 1; });
    games[50].edit_url = "/library/edit/";
    const library = await loadLibrary(games, (url, fields) => {
        assert.equal(url, "/library/edit/");
        assert.equal(fields.get("status"), "completed");
        return { success: true, status: "completed", status_display: "Completed" };
    });
    const {
        elements, statusButtons, observer, cardTitles, change, window, restoredScrollPositions, requests,
    } = library;

    await change("libraryGenre", "rpg");
    await change("librarySort", "title_desc");
    await statusButtons.get("playing").dispatch("click");
    observer.intersect();
    assert.equal(cardTitles().length, 48);
    window.scrollY = 1240;
    const edit = findElement(elements.libraryGrid, node => node.textContent === "Edit Status");
    await edit.dispatch("click");
    elements.libraryStatusSelect.value = "completed";
    await elements.libraryEditSave.dispatch("click");

    assert.equal(elements.libraryGenre.value, "rpg");
    assert.equal(elements.librarySort.value, "title_desc");
    assert.equal(statusButtons.get("playing").attributes["aria-pressed"], "true");
    assert.equal(elements.libraryResultCount.textContent, "50 games found");
    assert.equal(window.location.searchParams.get("status"), "playing");
    assert.equal(cardTitles().length, 48);
    assert.equal(cardTitles()[0], "Game 50");
    assert.equal(elements.playingGames.textContent, "50");
    assert.equal(elements.completedGames.textContent, "1");
    assert.equal(elements.libraryEditModal.hidden, true);
    assert.deepEqual(restoredScrollPositions, [1240]);
    assert.deepEqual(requests, [["GET", "/library/data/"], ["POST", "/library/edit/"]]);
});

test("checks the saved status after a lost response without submitting again", async () => {
    const games = [game("Fixture", {id: 42, status: "playing", edit_url: "/library/edit/"})];
    const {elements, requests} = await loadLibrary(games, () => {
        games[0].status = "completed";
        games[0].status_display = "Completed";
        throw new Error("The response was lost");
    });
    await findElement(elements.libraryGrid, node => node.textContent === "Edit Status").dispatch("click");
    elements.libraryStatusSelect.value = "completed";
    await elements.libraryEditSave.dispatch("click");
    assert.equal(elements.libraryEditModal.hidden, true);
    assert.equal(elements.completedGames.textContent, "1");
    assert.deepEqual(requests, [["GET", "/library/data/"], ["POST", "/library/edit/"], ["GET", "/library/data/"]]);
});

test("Steam link restores ownership and searches the original Steam title", async () => {
    const {change, travel, elements, cardTitles} = await loadLibrary([
        game("Other"), game("Garden", {is_on_steam: true, steam_name: "Botanical"}),
    ], undefined, {path: "/library/?platform=steam"});
    assert.deepEqual(cardTitles(), ["Garden"]);
    await change("librarySource", "all");
    await travel(-1);
    assert.equal(elements.librarySource.value, "steam");
    await change("librarySearch", "botanical", "input");
    assert.deepEqual(cardTitles(), ["Garden"]);
});
