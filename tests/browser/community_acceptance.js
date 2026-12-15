const assert = require("node:assert/strict");
const { setTimeout: delay } = require("node:timers/promises");
const { createInterface } = require("node:readline");

const input = createInterface({ input: process.stdin });
const send = message => process.stdout.write(JSON.stringify(message) + "\n");
input.once("line", line => main(JSON.parse(line)).catch(error => {
    console.error(error.message || String(error));
    process.exitCode = 1;
}).finally(() => {
    input.close();
    process.stdin.destroy();
}));

async function main(config) {
    const calls = new Map();
    const responses = [];
    const exceptions = [];
    let requestId = 0;
    let loginAttempt = 0;
    let networkFault;
    let pendingDialog;

    function call(method, params = {}) {
        return new Promise((resolve, reject) => {
            const id = ++requestId;
            const timeout = setTimeout(() => {
                calls.delete(id);
                reject(Error("Timed out calling " + method));
            }, 12000);
            calls.set(id, {
                resolve: result => { clearTimeout(timeout); resolve(result); },
                reject: error => { clearTimeout(timeout); reject(error); },
            });
            send({ id, method, params });
        });
    }

    input.on("line", line => {
        const message = JSON.parse(line);
        if (message.id) {
            const pending = calls.get(message.id);
            if (!pending) return;
            calls.delete(message.id);
            if (message.error) pending.reject(Error(message.error.message));
            else pending.resolve(message.result);
            return;
        }
        const { method, params } = message;
        if (method === "Network.responseReceived") {
            const url = new URL(params.response.url);
            if (url.origin === config.origin) responses.push({ path: url.pathname, status: params.response.status });
        }
        if (method === "Network.requestWillBeSent" && params.redirectResponse) {
            const url = new URL(params.redirectResponse.url);
            if (url.origin === config.origin) responses.push({ path: url.pathname, status: params.redirectResponse.status });
        }
        if (method === "Runtime.exceptionThrown") {
            exceptions.push(params.exceptionDetails.exception?.description || params.exceptionDetails.text);
        }
        if (method === "Log.entryAdded" && params.entry.scope !== "network" &&
            params.entry.source === "javascript" && params.entry.level === "error") {
            exceptions.push(params.entry.text);
        }
        if (method === "Page.javascriptDialogOpening") {
            pendingDialog = params.message;
            call("Page.handleJavaScriptDialog", { accept: true }).catch(error => exceptions.push(error.message));
        }
        if (method === "Fetch.requestPaused") {
            const handling = networkFault;
            if (handling && params.request.url.includes(handling.search)) {
                networkFault = null;
                delay(700).then(() => call("Fetch.fulfillRequest", {
                    requestId: params.requestId, responseCode: 503,
                    responseHeaders: [{ name: "Retry-After", value: "1" }],
                })).catch(error => exceptions.push(error.message));
            } else {
                call("Fetch.continueRequest", { requestId: params.requestId }).catch(error => exceptions.push(error.message));
            }
        }
    });

    const evaluate = async expression => {
        const evaluated = await call("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
        if (evaluated.exceptionDetails) throw Error(evaluated.exceptionDetails.exception?.description || expression);
        return evaluated.result.value;
    };
    const encode = JSON.stringify;
    const contains = (text, selector = "[data-community-fragment]") =>
        "(" + "(document.querySelector(" + encode(selector) + ")?.innerText || '').includes(" + encode(text) + "))";
    const textOf = selector => evaluate("document.querySelector(" + encode(selector) + ")?.innerText || ''");
    async function until(expression, label = expression) {
        const deadline = Date.now() + 8500;
        while (Date.now() < deadline) {
            if (await evaluate(expression)) return;
            await delay(50);
        }
        const path = await evaluate("location.pathname");
        throw Error("Expected " + label + " at " + path);
    }
    const seen = (text, selector) => until(contains(text, selector), text);
    const gone = (text, selector) => until("!" + contains(text, selector), "absence of " + text);

    async function navigate(path, expected = 200) {
        const before = responses.length;
        await call("Page.navigate", { url: config.origin + path });
        const pathname = new URL(path, config.origin).pathname;
        const deadline = Date.now() + 8500;
        while (!responses.slice(before).some(row => row.path === pathname && row.status === expected)) {
            if (Date.now() > deadline) {
                const statuses = responses.slice(before).filter(row => row.path === pathname);
                throw Error("Expected HTTP " + expected + " for " + pathname + " (" + JSON.stringify(statuses) + ")");
            }
            await delay(35);
        }
        if (expected < 300 || expected >= 400) {
            await until("location.pathname === " + encode(pathname) + " && document.readyState === 'complete'");
        }
    }

    async function click(selector, text = "") {
        const match = "Array.from(document.querySelectorAll(" + encode(selector) + ")).find(node => node.getClientRects().length && !node.disabled && (!" +
            encode(text) + " || node.innerText.trim() === " + encode(text) + "))";
        await until("Boolean(" + match + ")", selector + " " + text);
        const point = await evaluate("(() => {const node = " + match + "; node.scrollIntoView({block:'center'}); const rect = node.getBoundingClientRect(); return {x:rect.x + rect.width/2,y:rect.y + rect.height/2}; })()");
        await call("Input.dispatchMouseEvent", { type: "mousePressed", ...point, button: "left", clickCount: 1 });
        await call("Input.dispatchMouseEvent", { type: "mouseReleased", ...point, button: "left", clickCount: 1 });
    }

    async function fill(selector, value) {
        await until("Boolean(document.querySelector(" + encode(selector) + "))", selector);
        await evaluate("(() => {const field = document.querySelector(" + encode(selector) + "); field.focus(); field.select(); })()");
        await call("Input.insertText", { text: value });
    }

    async function select(selector, value) {
        await until("Boolean(document.querySelector(" + encode(selector) + "))", selector);
        await evaluate("(() => {const field = document.querySelector(" + encode(selector) + "); field.value = " +
            encode(value) + "; field.dispatchEvent(new Event('change', {bubbles:true})); })()");
    }

    async function login(username, next) {
        assert.ok(typeof next === "string" && next.startsWith("/"), "A local sign-in destination is required.");
        // Use the application's sign-out flow so account switches clear the authenticated session on the server.
        if (await evaluate("!!document.querySelector('#profileDropdownButton')")) {
            if (await evaluate("document.querySelector('#profileDropdownMenu').hidden")) {
                await click("#profileDropdownButton");
            }
            await click("#profileDropdownMenu form button[type=submit]");
            await until("location.pathname === '/' && document.readyState === 'complete' && !document.querySelector('#profileDropdownButton')");
        } else if (await evaluate("!!document.querySelector('#logout-form button')")) {
            await click("#logout-form button");
            await until("document.readyState === 'complete' && !document.querySelector('#logout-form')");
        } else {
            // Access-denied pages have no account menu.
            await call("Network.clearBrowserCookies");
        }
        await navigate("/login/?next=" + encodeURIComponent(next) + "&attempt=" + (++loginAttempt));
        await fill("input[name=username]", username);
        await fill("input[name=password]", config.password);
        assert.equal(await evaluate("document.querySelector('#username').value"), username);
        assert.ok(await evaluate("document.querySelector('#password').value.length === " + config.password.length));
        const before = responses.length;
        await click("#loginButton");
        try {
            await until("location.pathname === " + encode(next) + " && document.readyState === 'complete'", "signed-in destination");
        } catch (error) {
            const loginError = await textOf("#loginError");
            throw Error(error.message + " " + loginError + " " + JSON.stringify(responses.slice(before)));
        }
    }

    async function action(label, notice, selector = "[data-community-fragment] button") {
        await click(selector, label);
        await seen(notice, "[data-community-status]");
        await until("document.querySelector('[data-community-fragment]').getAttribute('aria-busy') === 'false'");
    }

    async function pathFor(selector, text) {
        return evaluate("Array.from(document.querySelectorAll(" + encode(selector) + ")).find(link => link.innerText.trim() === " +
            encode(text) + ")?.getAttribute('href')");
    }

    async function adminModerate(model, title, state) {
        await navigate("/admin/games/" + model + "/");
        if (title) await click("#result_list tbody a", title);
        else await click("#result_list tbody th a");
        await select("select[name=moderation_status]", state);
        await click("input[name=_save]");
        await until("location.pathname === '/admin/games/" + model + "/' && document.readyState === 'complete'", "admin save");
    }

    function pass(number, name) {
        send({ progress: "PASS " + number + " " + name });
    }

    try {
        await Promise.all(["Page.enable", "Runtime.enable", "Network.enable", "Log.enable"].map(method => call(method)));
        await call("Network.setCacheDisabled", { cacheDisabled: true });
        await call("Network.setBlockedURLs", { urls: [
            "https://api.steampowered.com/*", "https://store.steampowered.com/api/*",
            "https://api.igdb.com/*", "https://id.twitch.tv/*",
        ] });
        const sofia = "/communities/c/sofia/";
        const interests = sofia + "interests/";
        const discussions = sofia + "discussions/";
        const varna = "/communities/c/varna/";
        const burgas = "/communities/c/burgas/";
        const pleven = "/communities/c/pleven/";
        const existingPost = "What makes a strong opening strategy?";
        const player = config.accounts["Demo Player 01"];
        const observer = config.accounts["Demo Observer"];
        const moderator = config.accounts["Demo Moderator"];
        await login(player, "/communities/");
        await seen("All Communities");
        await seen("Veliko Tarnovo Gaming");
        pass(1, "Communities Catalog");

        await fill(".community-filters input[name=q]", "Varna");
        await select("select[name=city]", "Varna");
        await click(".community-filters button", "Search");
        await gone("Sofia Gaming");
        await seen("Varna Gaming");
        await click("[data-community-load]", "Clear filters");
        await seen("Sofia Gaming");
        const race = await evaluate("Array.from(document.querySelector('select[name=genre]').options).find(option => option.text === 'Racing').value");
        await select("select[name=genre]", race);
        await click(".community-filters button", "Search");
        await gone("Varna Gaming");
        await seen("Burgas Gaming");
        pass(2, "Search and city / gaming-interest filters");

        await navigate(pleven);
        await action("Join Community", "You joined this community.");
        await seen("Joined");
        pass(3, "Join Community");
        await click(".community-nav a", "My Communities");
        await seen("Pleven Gaming");
        await seen("Varna Gaming");
        await seen("Sofia Gaming");
        await seen("Burgas Gaming");
        pass(4, "My Communities");
        await navigate(pleven);
        await action("Leave Community", "You left this community.");
        assert.match(pendingDialog, /Leave this community/);
        await gone("Manage my gaming interests");
        pass(5, "Leave Community");

        await navigate(interests);
        await fill(".community-filters input[name=q]", "Amber");
        await click(".community-filters button", "Find games");
        await seen("Amber Quest");
        await action("Add interest", "Interest saved.");
        await seen("Amber Quest", ".community-panel:last-child");
        await action("Remove interest", "Interest removed.", ".community-panel:last-child li:nth-child(1) button");
        await gone("Amber Quest", ".community-panel:last-child");
        pass(6, "Gaming Interests");

        await navigate(burgas);
        await seen("Moon Circuit");
        await seen("Published snapshot");
        assert.ok(await evaluate("Array.from(document.images).some(img => img.src.includes('game-1.png') && img.naturalWidth > 0)"));
        pass(7, "Popular Games");
        await click("[data-mosaic-genre]", "Racing");
        await until("document.querySelector('.community-highlight')?.innerText.includes('Moon Circuit')", "genre match");
        await seen("Racing appears in the snapshot", "[data-mosaic-status]");
        await click("[data-mosaic-clear]", "Clear Selection");
        await until("!document.querySelector('.community-highlight')");
        pass(8, "Popular Genres and Genre Mosaic");
        for (const [path, expected] of [[sofia, ["RPG", "Simulation", "Strategy"]],
            [burgas, ["Action", "Adventure", "Racing"]], [varna, ["Adventure", "RPG", "Sandbox"]]]) {
            await navigate(path);
            await seen("Community Gaming DNA");
            assert.deepEqual(await evaluate("Array.from(document.querySelectorAll('[data-mosaic-genre]'), item => item.dataset.genreName)"), expected);
        }
        send({ progress: "PASS G.12 Gaming DNA profiles and qualitative explanations" });
        await navigate(pleven);
        await seen("Not enough community data yet.");
        pass(9, "Insufficient community data");

        await navigate(discussions);
        const existingPath = await pathFor(".community-list a", existingPost);
        await fill("input[name=starter]", "Moon");
        await click(".community-starter form button", "Find a game");
        await until("Boolean(document.querySelector('[data-starter-game] option[value=\"1\"]'))");
        await select("[data-starter-game]", "1");
        await select("[data-starter-category]", "tips");
        await click("[data-starter-insert]", "Use suggested question");
        assert.match(await evaluate("document.querySelector('[data-starter-content]').value"), /strategy.*Moon Circuit/);
        await fill("[data-starter-title]", "Chrome demo discussion");
        await click("[data-community-action] button", "Create Post");
        await seen("Saved for moderation.", "[data-community-status]");
        await gone("Chrome demo discussion");
        await click(".community-nav a", "My Contributions");
        await seen("Chrome demo discussion");
        await seen("I would practise the opening in isolation");
        await seen("Rejected");
        let editPath = await pathFor(".community-list a", "Edit Post");
        const rejectedPath = editPath.replace(/edit\/$/, "");
        await click(".community-list a", "Edit Post");
        await fill("[data-starter-title]", "Chrome demo discussion edited");
        await click("[data-community-action] button", "Save changes");
        await seen("Chrome demo discussion edited");
        pass(10, "Create and edit post with Discussion Starter");

        await login(moderator, "/admin/");
        await adminModerate("communitypost", "Chrome demo discussion edited", "rejected");
        await navigate(rejectedPath, 404);
        await adminModerate("communitypost", "Chrome demo discussion edited", "approved");
        await navigate(rejectedPath);
        await seen("Chrome demo discussion edited");
        await until("document.querySelector('.community-discussion-cover')?.naturalWidth > 0", "linked discussion artwork");
        await click(".community-panel a", "Moon Circuit");
        await seen("Related Discussions", "#related-discussions-title");
        await seen("Chrome demo discussion edited", "section[aria-labelledby=related-discussions-title]");
        await navigate(discussions);
        await select("select[name=game]", "1");
        await click(".community-filters button", "Search");
        await seen("Chrome demo discussion edited");
        await gone("Cargo routes worth practicing");
        send({ progress: "PASS G.12 Starter keeps the linked game and approved Related Discussions can be filtered" });
        pass(11, "Moderation rejection and approval");

        await login(player, existingPath);
        await fill("textarea[name=content]", "A browser-tested opening tip.");
        await action("Add Comment", "Saved for moderation.");
        await gone("A browser-tested opening tip.");
        await login(moderator, "/admin/");
        await adminModerate("communitycomment", "", "approved");
        await login(player, existingPath);
        await seen("A browser-tested opening tip.");
        pass(12, "Comments and pre-moderation");
        await action("Like", "Like saved.");
        await action("Unlike", "Like removed.");
        pass(13, "Like and Unlike");

        await login(observer, existingPath);
        await click(".community-report summary", "Report");
        await select(".community-report select", "spam");
        await action("Send report", "Your report was received.", ".community-report button");
        assert.ok(!(await textOf("[data-community-fragment]")).includes(observer));
        await login(moderator, "/admin/");
        await navigate("/admin/games/communityreport/");
        await click("#result_list tbody a", existingPost);
        assert.equal(await evaluate("Boolean(document.querySelector('[name=reporter]'))"), false);
        await select("select[name=status]", "dismissed");
        await click("input[name=_save]");
        await until("location.pathname === '/admin/games/communityreport/' && document.readyState === 'complete'");
        pass(14, "Report from a nonmember and moderator review");

        await navigate("/communities/events/");
        await seen("Moon Circuit Time Trial");
        await seen("Star Foundry Strategy Night");
        pass(15, "Events Catalog");
        await click(".community-card a", "Moon Circuit Time Trial");
        await seen("Demo Organizer");
        await seen("Demo event");
        await seen("Facilitated Demo");
        pass(16, "Event Details");

        await navigate("/communities/events/");
        await select("select[name=category]", "racing");
        await click(".community-filters button", "Filter Events");
        await gone("Star Foundry Strategy Night");
        await seen("Moon Circuit Time Trial");
        await select("select[name=category]", "");
        await select("select[name=period]", "completed");
        await click(".community-filters button", "Filter Events");
        await seen("Cooperative Board Games");
        pass(17, "Event filtering and completed state");
        await navigate(varna);
        await seen("No upcoming demo events.");
        await seen("Discussions");
        await seen("Gaming Interests");
        pass(18, "Community without events");

        await login(observer, "/communities/");
        await navigate("/admin/games/communitypost/", 302);
        await navigate(interests, 403);
        await navigate(varna);
        const rejected = await evaluate("fetch(" + encode(sofia + "actions/join/") +
            ", { method: 'POST', headers: { Accept: 'application/json' } }).then(response => response.status)");
        assert.equal(rejected, 403);
        pass(19, "Unauthorized moderation, membership operations and CSRF");

        await call("Network.clearBrowserCookies");
        await navigate(sofia, 404);
        await navigate("/communities/events/", 404);
        const guestResponses = responses.length;
        await navigate("/");
        await seen("Live release information is unavailable in the offline demo.", "body");
        assert.ok(responses.slice(guestResponses).some(row => row.path === "/upcoming/data/" && row.status === 200));
        assert.ok(!responses.slice(guestResponses).some(row => row.path.startsWith("/games-demo-assets/")));
        await navigate("/games/1/");
        await seen("No cover available", ".game-detail-cover");
        await gone("Related Discussions", "body");
        await navigate("/games-demo-assets/game-1.png", 404);

        await navigate("/register/");
        const offRosterName = "demo-browser-registrant";
        await fill("[name=username]", offRosterName);
        await fill("[name=password1]", config.password);
        await fill("[name=password2]", config.password);
        await click("#registerButton");
        await until("location.pathname === '/login/' && document.readyState === 'complete'", "registered redirect");
        await login(offRosterName, "/");
        await seen("Live release information is unavailable in the offline demo.", "body");
        assert.ok(await evaluate("!document.querySelector('img[src*=\"/games-demo-assets/\"]')"));
        await navigate("/games/1/");
        await seen("No cover available", ".game-detail-cover");
        await gone("Related Discussions", "body");
        await navigate(sofia, 404);
        await navigate("/games-demo-assets/game-1.png", 404);
        send({ progress: "PASS G.12 guest and registered artwork fallbacks, offline Home and unchanged access restrictions" });
        pass(20, "Direct URL access without approved session");

        await login(player, "/communities/");
        await call("Fetch.enable", { patterns: [{ urlPattern: config.origin + "/communities/?*" }] });
        networkFault = { search: "q=Varna" };
        await fill(".community-filters input[name=q]", "Varna");
        await click(".community-filters button", "Search");
        await seen("Loading", "[data-community-status]");
        await seen("Could not load this section.", "[data-community-error]");
        await click("[data-community-retry]", "Retry");
        await seen("Varna Gaming");
        await gone("Sofia Gaming");
        await call("Fetch.disable");
        pass(21, "Loading, controlled HTTP 503 and recovery");

        await navigate(sofia);
        await action("Plan to Play", "Saved as Plan to Play in My Library.", 'form[action$="/games/2/save/"] button');
        await seen("My Library · Plan to Play");
        const overlap = await evaluate("Array.from(document.querySelectorAll('[data-community-recommendations] article h3'), node => node.innerText)" +
            ".some(title => Array.from(document.querySelectorAll('[data-mosaic-title]')).some(node => node.innerText === title))");
        assert.equal(overlap, false);
        await seen("with the published genres.", "[data-community-recommendations]");
        const gameId = await evaluate("Array.from(document.querySelectorAll('[data-community-recommendations] article')).find(card => " +
            "card.querySelector('h3').innerText === 'Astral Switchyard').querySelector('form').action.split('/').at(-3)");
        await action("Plan to Play", "Saved as Plan to Play in My Library.",
            'form[action$="/games/' + gameId + '/save-recommended/"] button');
        await navigate("/games/2/");
        await seen("Star Foundry", "body");
        await until("document.querySelector('.game-detail-cover img')?.naturalWidth > 0", "approved game artwork");
        await click("#dashboard-navigation a", "My Library");
        await seen("Star Foundry", "body");
        await seen("Astral Switchyard", "body");
        send({ progress: "PASS G.12 explained recommendations and recommended-game Plan to Play" });
        pass(22, "Game Details, My Library and Plan to Play integration");

        await login(moderator, "/admin/");
        await navigate("/admin/games/community/");
        const row = await evaluate("Array.from(document.querySelectorAll('#result_list tbody tr')).findIndex(tr => " +
            "tr.innerText.includes('Ruse Gaming')) + 1");
        assert.ok(row > 0);
        await click("#result_list tbody tr:nth-child(" + row + ") input[type=checkbox]");
        await select("select[name=action]", "publish_snapshot");
        await click("button[name=index]");
        await seen("The community statistics snapshot was published.", ".messagelist");
        await navigate("/communities/c/ruse/");
        await seen("Published snapshot");
        send({ progress: "PASS Additional: publish a snapshot through Django Admin" });

        const sofiaEvents = sofia + "events/";
        await login(config.accounts["Demo Organizer"], sofiaEvents);
        await fill("input[name=title]", "Chrome Organizer Workshop");
        await fill("textarea[name=description]", "A sample strategy workshop.");
        await select("[data-community-action] select[name=category]", "strategy");
        await select("select[name=age_category]", "all_ages");
        await select("select[name=supervision]", "facilitated_demo");
        const day = new Date(Date.now() + 72 * 60 * 60 * 1000).toISOString().slice(0, 10);
        await select("input[name=scheduled_at]", day + "T18:00");
        await action("Submit Demo Event", "Demo event submitted for moderation.");
        await gone("Chrome Organizer Workshop");
        await login(moderator, "/admin/");
        await adminModerate("communityevent", "Chrome Organizer Workshop", "approved");
        await navigate(sofiaEvents);
        await seen("Chrome Organizer Workshop");
        send({ progress: "PASS Additional: submit and moderate a demo event through the UI" });

        const unexpected = responses.filter(row => row.status >= 500);
        assert.ok(unexpected.every(row => row.path === "/communities/" && row.status === 503), JSON.stringify(unexpected));
        assert.deepEqual(exceptions, []);
        assert.ok(responses.some(row => row.path === sofia && row.status === 404));
        const forwardStatus = await evaluate("fetch('/communities/', {headers:{'X-Forwarded-For':'192.0.2.1'}}).then(response => response.status)");
        assert.equal(forwardStatus, 404);
        pass(23, "Loopback guard, HTTP responses and JavaScript console");
    } finally {
        send({ method: "Browser.close", id: ++requestId });
    }
}
