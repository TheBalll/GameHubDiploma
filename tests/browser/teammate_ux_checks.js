const assert = require("node:assert/strict");
const { setTimeout: delay } = require("node:timers/promises");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");

async function checkWithoutScripts(call, origin) {
    // Use native inputs and the Chrome DOM protocol while page scripts are disabled.
    async function find(selector) {
        for (let attempt = 0; attempt < 80; attempt++) {
            await delay(50);
            try {
                const { root } = await call("DOM.getDocument");
                const { nodeId } = await call("DOM.querySelector", { nodeId: root.nodeId, selector });
                if (nodeId) return nodeId;
            } catch (error) {
                if (!error.message.includes("node with given id")) throw error;
            }
        }
        throw Error("Missing fallback: " + selector);
    }
    async function press(selector) {
        const nodeId = await find(selector);
        await call("DOM.scrollIntoViewIfNeeded", { nodeId });
        const { model } = await call("DOM.getBoxModel", { nodeId });
        const x = (model.border[0] + model.border[4]) / 2;
        const y = (model.border[1] + model.border[5]) / 2;
        for (const type of ["mousePressed", "mouseReleased"]) {
            await call("Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1 });
        }
    }
    await call("Emulation.setScriptExecutionDisabled", { value: true });
    try {
        await call("Page.navigate", { url: origin + "/teammates/" });
        await press('[data-total="38"] .teammates-pagination:not([hidden]) [data-next-page]');
        await find('[data-page="2"]');
        await press("#id_q");
        await call("Input.insertText", { text: "Moon Circuit" });
        await press("[data-apply-filters]:not([hidden])");
        await find('[data-page="1"][data-total="1"]');
    } finally {
        await call("Emulation.setScriptExecutionDisabled", { value: false });
    }
}

module.exports = async function checkUsability({
    call, evaluate, until, navigate, click, heading, signIn, responses, origin, failNext, progress,
}) {
    const directory = process.env.GAMEHUB_UX_SCREENSHOTS === "1"
        ? fs.mkdtempSync(path.join(os.tmpdir(), "gamehub-h101-review-")) : null;
    if (directory) progress("Review images: " + directory);
    async function screenshot(name) {
        if (!directory) return;
        const { data } = await call("Page.captureScreenshot", { format: "jpeg", quality: 87 });
        fs.writeFileSync(path.join(directory, name + ".jpg"), Buffer.from(data, "base64"));
    }
    const change = (id, value) => evaluate(`(() => {
        const field = document.getElementById(${JSON.stringify(id)});
        field.value = ${JSON.stringify(value)};
        field.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    const count = "document.querySelectorAll('[data-team-id]').length";
    const ready = "document.querySelector('[data-team-results]')?.getAttribute('aria-busy') === 'false'";
    const waitFor = (number, query = "") => until(`${ready} && ${count} === ${number} && location.search.includes(${JSON.stringify(query)})`);
    const bottom = () => evaluate("scrollTo(0,document.documentElement.scrollHeight)");
    await waitFor(12);
    await screenshot("start");
    assert.ok(await evaluate("document.querySelector('[data-apply-filters]').hidden && document.querySelector('.teammates-pagination').hidden"));
    await evaluate("document.querySelector('#id_q').focus()");
    const before = responses.length;
    for (const text of ["Star", " ", "Foundry"]) await call("Input.insertText", { text });
    await evaluate("document.activeElement.setSelectionRange(3,3)");
    await waitFor(2, "q=Star+Foundry");
    assert.equal(responses.slice(before).filter(([url]) => url.includes("?q=")).length, 1);
    assert.ok(await evaluate("document.activeElement.id === 'id_q' && document.activeElement.selectionStart === 3"));
    await evaluate("document.querySelector('#id_q').select()");
    await call("Input.dispatchKeyEvent", { type: "keyDown", key: "Backspace", windowsVirtualKeyCode: 8 });
    await call("Input.dispatchKeyEvent", { type: "keyUp", key: "Backspace", windowsVirtualKeyCode: 8 });
    await waitFor(12);
    await change("id_mode", "multiplayer");
    await change("id_mode", "co_op");
    await change("id_playstyle", "strategic");
    await until(ready + " && location.search === '?mode=co_op&playstyle=strategic'");
    await click("[data-team-advanced] summary");
    await change("id_places", "2");
    await change("id_sort", "open");
    await until(ready + " && location.search.includes('places=2&sort=open')");
    assert.ok(await evaluate("document.querySelector('[data-open-only]').checked"));
    await click("[data-open-only]");
    await until(ready + " && !location.search.includes('places=')");
    await click(".teammates-clear");
    await until(ready + " && location.search === ''");
    await click("[data-open-only]");
    await heading("35 teams found");
    await click(".teammates-chips a");
    await heading("38 teams found");
    assert.ok(await evaluate("!document.querySelector('[data-open-only]').checked && !document.querySelector('#id_places').value"));
    progress("PASS H.10.1 live typing, deletion, focus, debounce, rapid mode, playstyle, sorting and synced open places");

    await screenshot("filters");
    await click("[data-role-finder] summary");
    await evaluate(`(() => {
        const category = document.querySelector('[data-picker-category]');
        category.value = 'strategy';
        category.dispatchEvent(new Event('change', {bubbles:true}));
        document.querySelector('[data-role-search]').focus();
    })()`);
    await call("Input.insertText", { text: "Builder" });
    await call("Input.dispatchKeyEvent", { type: "keyDown", key: "ArrowDown", windowsVirtualKeyCode: 40 });
    await until("document.activeElement.matches('[data-pick-role=builder]:focus-visible')");
    for (const type of ["keyDown", "keyUp"]) {
        await call("Input.dispatchKeyEvent", { type, key: " ", code: "Space", windowsVirtualKeyCode: 32 });
    }
    await until(ready + " && location.search.includes('role=builder')");
    assert.ok(await evaluate(`document.querySelector('[data-role-search]').value === 'Builder' &&
        document.querySelector('[data-picker-category]').value === 'strategy' &&
        document.querySelector('[data-role-finder]').open && document.activeElement.getAttribute('aria-pressed') === 'true'`));
    await click("[data-clear-role]");
    await heading("38 teams found");
    await click("[data-all-roles]");
    for (const [width, height] of [[1280,720],[1366,768],[1440,900],[1920,1080],[2560,1440]]) {
        await call("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
        await evaluate("document.activeElement.blur(); scrollTo(0,0); document.querySelector('[data-team-filters]').scrollTop=0");
        await until("document.querySelector('[data-team-art]').naturalWidth > 0");
        await screenshot("discover-" + width);
        await evaluate("scrollTo(0,580); document.querySelector('.teammates-fit-settings summary').focus()");
        await until(`(() => {
            const panel = document.querySelector('[data-team-filters]');
            const rect = panel.getBoundingClientRect();
            const focus = document.activeElement.getBoundingClientRect();
            const nav = document.querySelector('.gh-site-header').getBoundingClientRect();
            return rect.top >= nav.bottom && rect.top < nav.bottom + 32 && rect.bottom <= innerHeight && focus.bottom <= rect.bottom &&
                document.documentElement.scrollWidth <= innerWidth && panel.scrollWidth <= panel.clientWidth + 1;
        })()`);
        await screenshot("sticky-" + width);
    }
    progress("PASS H.10.1 role picker keyboard, clear, retained search, sticky filters and focus at five desktop sizes");
    await call("Emulation.setDeviceMetricsOverride", { width: 1366, height: 768, deviceScaleFactor: 1, mobile: false });
    await navigate("/teammates/?sort=game");
    await click("[data-team-advanced] summary");
    failNext("page=2");
    await bottom();
    await heading("Could not load more teams");
    await screenshot("retry");
    await click("[data-load-more]");
    await waitFor(24);
    assert.equal(await evaluate("document.querySelector('[data-load-more]').innerText"), "Load more teams");
    await bottom();
    await waitFor(36);
    await bottom();
    await waitFor(38);
    await heading("All teams loaded");
    assert.equal(await evaluate("new Set([...document.querySelectorAll('[data-team-id]')].map(card => card.dataset.teamId)).size"), 38);
    assert.ok(await evaluate("!location.search.includes('page=')"));
    await bottom();
    await screenshot("end");
    const y = await evaluate("scrollY");
    const last = ".teammates-grid .teammates-card:last-child";
    await click(last + " h3 a");
    await heading("Places on this team");
    await evaluate("history.back()");
    await waitFor(38, "sort=game");
    await until("Math.abs(scrollY - " + y + ") < 5 && document.querySelector('[data-team-advanced]').open");
    await evaluate("history.forward()");
    await heading("Places on this team");
    await evaluate("history.back()");
    await waitFor(38, "sort=game");
    await until("Math.abs(scrollY - " + y + ") < 5");
    await click(last + " .teammates-card-art");
    await heading("Places on this team");
    await click("[data-team-back] a");
    await waitFor(38, "sort=game");
    await until("Math.abs(scrollY - " + y + ") < 5 && document.querySelector('[data-team-advanced]').open");
    progress("PASS H.10.1 append retry, 38 unique cards, title, cover, Back and explicit return at original depth");

    await navigate("/teammates/");
    await evaluate(`window.originalFetch = fetch;
        window.fetch = (...args) => String(args[0]).includes('page=2')
            ? originalFetch(...args).then(response => new Promise(resolve => { window.releasePage = () => resolve(response); }))
            : originalFetch(...args); true`);
    await bottom();
    await until("!!window.releasePage");
    await heading("Loading more teams");
    await change("id_mode", "battle_royale");
    await waitFor(1, "mode=battle_royale");
    await evaluate("window.releasePage(); window.fetch = window.originalFetch; true");
    await delay(100);
    await waitFor(1);
    await heading("Final Light");
    progress("PASS H.10.1 delayed page cannot append to a new filter");
    await evaluate("document.querySelector('#id_q').focus()");
    await call("Input.insertText", {text: "Final"});
    await waitFor(1, "q=Final&mode=battle_royale");
    await click("[data-team-advanced] summary");
    await change("id_places", "1");
    await waitFor(1, "places=1");
    await evaluate("document.querySelector('.teammates-card-art').focus()");
    await call("Input.dispatchKeyEvent", { type: "keyDown", key: "Tab", code: "Tab", windowsVirtualKeyCode: 9 });
    await until("document.activeElement.matches('.teammates-card h3 a:focus-visible')");
    await click(".teammates-card h3 a");
    await heading("Back to Discover Teams");
    await click("[data-team-back] a");
    await waitFor(1, "q=Final&mode=battle_royale&places=1");
    assert.ok(await evaluate(`document.querySelector('#id_q').value === 'Final' &&
        document.querySelector('#id_mode').value === 'battle_royale' &&
        document.querySelector('[data-open-only]').checked && document.querySelector('[data-team-advanced]').open`));
    progress("PASS H.10.1 keyboard card links and restoration of search, mode and advanced filters");

    const { identifier } = await call("Page.addScriptToEvaluateOnNewDocument", {
        source: "window.IntersectionObserver = undefined",
    });
    await navigate("/teammates/my-games/");
    await navigate("/teammates/");
    await call("Page.removeScriptToEvaluateOnNewDocument", { identifier });
    await bottom();
    await delay(250);
    await waitFor(12);
    const start = responses.length;
    await evaluate("const moreButton = document.querySelector('[data-load-more]'); moreButton.click(); moreButton.click(); true");
    await waitFor(24);
    assert.equal(responses.slice(start).filter(([url]) => url.includes("page=2")).length, 1);
    progress("PASS H.10.1 manual Load more without IntersectionObserver and duplicate click guard");

    await signIn("Demo Moderator", "/teammates/my-games/");
    await heading("13 teams found");
    await bottom();
    await waitFor(13);
    assert.equal(await evaluate("document.querySelectorAll('[data-group]').length"), 12);
    const star = await evaluate(`[...document.querySelectorAll('[data-group]')].find(group =>
        group.querySelector('h3').innerText === 'Star Foundry').querySelectorAll('[data-team-id]').length`);
    assert.equal(star, 2);
    await bottom();
    await screenshot("groups");
    await click("[data-group]:last-of-type .teammates-card-link");
    await heading("Back to Teams for My Games");
    await click("[data-team-back] a");
    await waitFor(13);
    progress("PASS H.10.1 canonical game group spanning two pages and library return");
    await checkWithoutScripts(call, origin);
    progress("PASS H.10.1 JavaScript disabled, native Next link and Apply filters POST");

    await navigate("/teammates/my-games/");
    await waitFor(12);
    await bottom();
    await waitFor(13);
    await click("[data-group]:last-of-type .teammates-card-link");
    await heading("Back to Teams for My Games");
    const previousTeam = await evaluate("location.pathname");
    await call("Network.clearBrowserCookies");
    await navigate("/login/?next=/teammates/");
    await heading("Demo Player 01");
    assert.equal(await evaluate("document.querySelectorAll('a[href*=register]').length"), 0);
    await screenshot("login");
    await signIn("Demo Player 01", previousTeam);
    assert.ok(await evaluate("!document.querySelector('[data-team-back]').innerText.includes('Teams for My Games')"));
    await navigate("/teammates/my-games/");
    await waitFor(10);
    assert.equal(await evaluate("sessionStorage.getItem('teammates.return')"), null);
    progress("PASS H.10.1 local login instructions, hidden registration and account-bound return state");
    async function checkExpiredSnapshot(selector) {
        const path = await evaluate("location.pathname");
        const visible = `document.querySelector(${JSON.stringify(selector)})?.getClientRects().length > 0`;
        assert.ok(await evaluate(visible), path);
        const before = responses.length;
        await evaluate("dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}))");
        assert.equal(await evaluate(visible), false, path);
        assert.ok(await evaluate("!document.body.getClientRects().length"), path);
        await call("Network.clearBrowserCookies");
        await evaluate("dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))");
        await until(`document.readyState === 'complete' && !document.querySelector(${JSON.stringify(selector)})`);
        assert.ok(responses.slice(before).some(([url, status]) => url === origin + path && status === 404), path);
    }
    await checkExpiredSnapshot("[data-team-discovery]");
    await signIn("Demo Player 01", "/teammates/my-listings/");
    const edit = await evaluate("document.querySelector('a[href$=\"/edit/\"]').pathname");
    await checkExpiredSnapshot(".teammates-listings");
    for (const path of [edit, "/teammates/create/"]) {
        await signIn("Demo Player 01", path);
        if (path === "/teammates/create/") {
            // Return from a validation error by GET without replaying the POST.
            await evaluate("document.querySelector('[data-team-editor]').submit()");
            await until("document.readyState === 'complete' && !!document.querySelector('script[data-from-post]')");
            await evaluate("dispatchEvent(new PageTransitionEvent('pagehide', {persisted:true}))");
            await evaluate("dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))");
            await until("document.readyState === 'complete' && !!document.querySelector('[data-team-editor]') && !document.querySelector('script[data-from-post]')");
        }
        await checkExpiredSnapshot("[data-team-editor]");
    }
    await signIn("Demo Moderator", "/admin/games/teamlisting/");
    const review = await evaluate("document.querySelector('#result_list a[href$=\"/change/\"]').pathname");
    await checkExpiredSnapshot("#result_list");
    await signIn("Demo Moderator", review);
    await checkExpiredSnapshot(".teammates-review");
    progress("PASS H.11 simulated persisted pages hide discovery, listings, editors and moderation before rechecking access");
    await signIn("Demo Player 01", "/teammates/");
};
