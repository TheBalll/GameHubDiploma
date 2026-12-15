const assert = require("node:assert/strict");

module.exports = async function checkInnovation({ call, evaluate, until, navigate, click, heading, progress }) {
    const set = (id, value) => evaluate(`(() => {
        const input = document.getElementById(${JSON.stringify(id)});
        input.value = ${JSON.stringify(value)};
        input.dispatchEvent(new Event('change', {bubbles: true}));
    })()`);
    const value = id => evaluate(`document.getElementById(${JSON.stringify(id)}).value`);
    async function layout(selector) {
        for (const [width, height] of [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]]) {
            await call("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
            await until(`innerWidth === ${width}`);
            const fits = await evaluate(`(() => {
                const elements = [...document.querySelectorAll(${JSON.stringify(selector)})];
                return document.documentElement.scrollWidth <= innerWidth && elements.length > 0 &&
                    elements.every(element => element.clientWidth > 0 && element.scrollWidth <= element.clientWidth);
            })()`);
            assert.ok(fits, selector + " overflow at " + width);
        }
    }

    await navigate("/teammates/?q=Orbital");
    await click(".teammates-fit-settings summary");
    await click(".teammates-fit-settings button[name=compare]");
    await heading("Tell us a little more");
    await set("id_fit-playstyle", "learning");
    await set("id_fit-mode", "co_op");
    await set("id_fit-objective", "training");
    await click(".teammates-fit-settings [data-role-finder] summary");
    await evaluate(`const finder = document.querySelector('.teammates-fit-settings [data-role-search]');
        finder.value = 'pilot'; finder.dispatchEvent(new Event('input')); true`);
    await click(".teammates-fit-settings [data-role-results] [data-pick-role=pilot]");
    await click(".teammates-fit-settings button[name=compare]");
    await heading("Great fit");
    await heading("Preferred role unavailable");
    await call("Network.emulateNetworkConditions", { offline: false, latency: 600, downloadThroughput: -1, uploadThroughput: -1 });
    await set("id_fit-playstyle", "creative");
    assert.ok(await evaluate(`document.querySelector('[data-team-results]').getAttribute('aria-busy') === 'true'
        && !document.querySelector('.teammates-fit-result')
        && !new URL(document.querySelector('.teammates-card-link').href).searchParams.has('fit')`));
    await heading("Good fit");
    await call("Network.emulateNetworkConditions", { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
    await set("id_fit-playstyle", "learning");
    await heading("Great fit");
    assert.ok(await evaluate("new URLSearchParams(location.search).has('fit') && !/fit-|csrf/.test(location.search)"));
    const fitKey = await evaluate("new URLSearchParams(location.search).get('fit')");
    await set("id_mode", "co_op");
    await until("location.search.includes('mode=co_op') && document.querySelector('[data-team-results]').getAttribute('aria-busy') === 'false'");
    assert.equal(await evaluate("new URLSearchParams(location.search).get('fit')"), fitKey);
    await heading("Great fit");
    await layout(".teammates-fit-settings, .teammates-fit-result");
    await click(".teammates-card-link");
    await heading("Places on this team");
    assert.ok(await evaluate("!(/fit-|csrf|pilot/.test(JSON.stringify(history.state) + sessionStorage.getItem('teammates.return')))"));
    await heading("The team includes your preferred role");
    assert.ok(await evaluate("document.referrer === location.origin + '/'"));
    assert.ok(await evaluate("!location.search.includes('fit-')"));
    progress("PASS H.8 private comparison URL and origin-only referrer on team navigation");
    await heading("Team full");
    await until("document.querySelector('[data-team-role=pilot][data-preferred]') !== null");
    assert.equal(await evaluate("document.querySelectorAll('[data-choose-role]').length"), 0);
    await layout(".teammates-role-group, .teammates-fit-settings");
    await click("#team-fit a");
    await until("!location.search && !document.querySelector('.teammates-fit-result')");
    progress("PASS H.7.2 optional answers, great fit with an occupied role, explanations and clearing");

    await navigate("/teammates/my-games/?fit-role=builder&fit-playstyle=strategic");
    await heading("10 teams found");
    assert.equal(await evaluate("document.querySelectorAll('.teammates-game-group').length"), 8);
    assert.equal(await evaluate("document.querySelectorAll('.teammates-fit-result').length"), 10);
    await heading("Great fit");
    progress("PASS H.7.3 grouped library games and optional comparison without hiding teams");

    await navigate("/teammates/create/");
    await evaluate("document.querySelector('[data-game-search]').focus()");
    await call("Input.insertText", {text: "Star Foundry"});
    await until("document.querySelector('#game-options li strong')?.textContent === 'Star Foundry'");
    await click("#game-options li");
    await click("[data-editor-next]");
    await heading("Suggested demo goal");
    await set("id_objective", "training");
    await set("id_title", "Builder Demo Workshop");
    await set("id_description", "Practice setting up a station together.");
    await click("[data-editor-next]");
    await heading("Strategy & RTS demo template");
    await heading("No verified team mode");
    assert.ok(await evaluate("document.querySelector('[data-position-row] [data-role-suggestions] [data-pick-role=builder]') !== null"));
    await set("id_positions-0-role", "explorer");
    await click("[data-review-setup]");
    await click("[data-keep-setup]");
    assert.equal(await value("id_positions-0-role"), "explorer");
    await click("[data-review-setup]");
    await click("[data-apply-setup]");
    await heading("Suggestion applied");
    assert.ok(await evaluate("document.querySelectorAll('[data-position-row] [data-role-suggestions] [data-pick-role=builder]').length === 3"));
    assert.equal(await value("id_owner_role"), "strategist");
    assert.equal(await value("id_playstyle"), "learning");
    assert.equal(await value("id_positions-1-role"), "builder");
    await set("id_positions-1-count", "1");
    await click("[data-editor-back]");
    await click("[data-editor-next]");
    assert.equal(await value("id_positions-1-count"), "1");
    await until("document.querySelector('[data-preview-size]').textContent.includes('4 people')");
    await layout(".teammates-builder, .teammates-preview, .teammates-editor-position");
    await click("[data-editor-submit]");
    await heading("Your listing was sent for review");
    await heading("Under review");
    await heading("Requests paused");
    progress("PASS H.7.4 preview, cancel, apply, edit, retained settings, moderation and desktop layout");
};
