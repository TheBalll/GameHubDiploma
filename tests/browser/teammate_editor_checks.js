const assert = require("node:assert/strict");

module.exports = async function checkEditor({ call, evaluate, until, navigate, click, heading, progress }) {
    async function activated(label) {
        await until(`document.querySelector('[data-editor-steps] [aria-current="step"]').textContent === ${JSON.stringify(label)}`);
        const visible = await evaluate(`["back", "next", "submit"].filter(action =>
            document.querySelector("[data-editor-" + action + "]").getClientRects().length)`);
        const expected = {
            "Choose a Game": ["next"],
            "Choose Your Goal": ["back", "next"],
            "Build Your Team": ["back", "submit"],
        };
        assert.deepEqual(visible, expected[label]);
    }
    const fill = (selector, value) => evaluate(`(() => {
        const field = document.querySelector(${JSON.stringify(selector)});
        field.value = ${JSON.stringify(value)};
        field.dispatchEvent(new Event('input',{bubbles:true}));
        field.dispatchEvent(new Event('change',{bubbles:true}));
    })()`);
    const selectOption = (select, option) => evaluate(`(() => {
        const field = document.querySelector(${JSON.stringify(select)});
        field.value = [...field.options].find(item => item.textContent === ${JSON.stringify(option)}).value;
        field.dispatchEvent(new Event('change',{bubbles:true}));
    })()`);

    await call("Emulation.setDeviceMetricsOverride", { width: 1280, height: 720, deviceScaleFactor: 1, mobile: false });
    await navigate("/teammates/create/");
    await activated("Choose a Game");
    await click("[data-editor-next]");
    await until("!document.querySelector('[data-editor-error]').hidden");
    assert.ok(await evaluate("document.activeElement.matches('#id_game_id[aria-invalid=true]')"));
    await fill("[data-game-search]", "Star Foundry");
    await selectOption("#id_game_id", "Star Foundry");
    await until("document.querySelector('[data-preview-cover]').naturalWidth > 0");
    await click("[data-editor-next]");
    await activated("Choose Your Goal");
    await fill("#id_objective", "training");
    await fill("#id_title", "Chrome Team Editor Check");
    await fill("#id_description", "Practice in-game routes and build a station.");
    await click("[data-editor-next]");
    await activated("Build Your Team");
    await click("[data-editor-back]");
    await activated("Choose Your Goal");
    assert.equal(await evaluate("document.querySelector('#id_title').value"), "Chrome Team Editor Check");
    await click("[data-editor-next]");

    await click("[data-position-row] [data-role-finder] summary");
    await fill("[data-position-row] [data-picker-category]", "rpg");
    await fill("[data-position-row] [data-role-search]", "support");
    await click("[data-position-row] [data-role-results] [data-pick-role='support']");
    await fill("#id_positions-0-count", "2");
    await click("[data-add-position]");
    await fill("#id_positions-1-role", "builder");
    await click("[data-editor-advanced] summary");
    await fill("#id_mode", "co_op");
    await fill("#id_playstyle", "strategic");
    await until("document.querySelector('[data-preview-size]').textContent.includes('4 people') && " +
                "document.querySelector('[data-preview-roles]').textContent.includes('Builder')");
    assert.ok(await evaluate("document.documentElement.scrollWidth <= innerWidth"));
    await click("[data-editor-submit]");
    await heading("Your listing was sent for review");
    const listing = await evaluate("location.pathname");
    assert.match(listing, /^\/teammates\/\d+\/$/);
    progress("PASS H.4 three steps, retained values, role picker, preview and create for review");

    await navigate(listing + "edit/");
    await click("[data-editor-next]");
    await fill("#id_title", "Chrome Team Editor Check Revised");
    await click("[data-editor-next]");
    await until("document.querySelector('[data-preview-size]').textContent.includes('4 people')");
    await click("[data-editor-submit]");
    await heading("Chrome Team Editor Check Revised");
    await until("location.pathname === " + JSON.stringify(listing));
    await click('[data-listing-confirm][href$="/close/"]');
    await until("document.querySelector('dialog').open && document.activeElement.matches('[data-listing-cancel]')");
    await click("[data-listing-cancel]");
    await until("!document.querySelector('dialog').open");
    await click('[data-listing-confirm][href$="/close/"]');
    await click("[data-listing-submit]");
    await heading("Your listing is now closed");
    await click('[data-listing-confirm][href$="/archive/"]');
    await click("[data-listing-submit]");
    await heading("Your listing is now archived");
    await navigate("/teammates/my-listings/?status=archived");
    await heading("Chrome Team Editor Check Revised");
    progress("PASS H.4 edit, dialog cancellation, close, archive and listing history");
};
