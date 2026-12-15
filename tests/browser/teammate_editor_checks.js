const assert = require("node:assert/strict");

module.exports = async function checkEditor({ call, evaluate, until, navigate, click, heading, warnings, discardNext, progress }) {
    async function expectWarning(number) {
        for (let i = 0; i < 60 && warnings() < number; i++) await new Promise(resolve => setTimeout(resolve, 50));
        assert.equal(warnings(), number);
    }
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
    async function chooseGame(title) {
        if (await evaluate("document.querySelector('[data-game-search-wrap]').hidden")) {
            await click("[data-change-game]");
        }
        await fill("[data-game-search]", title);
        await until(`document.querySelector('#game-options li strong')?.textContent === ${JSON.stringify(title)}`);
        await click("#game-options li");
        await until(`document.querySelector('[data-editor-game-title]').textContent === ${JSON.stringify(title)}`);
        assert.equal(await evaluate("document.querySelector('#id_game_id').selectedOptions[0].textContent"), title);
    }

    async function checkGameDialog(title) {
        await click("[data-editor-details]");
        await until(`document.querySelector('#editor-game-dialog:modal [data-game-preview] h3')?.textContent === ${JSON.stringify(title)}`);
        assert.ok(await evaluate("document.activeElement.matches('[data-game-close]')"));
        await click("[data-game-close]");
        await until("!document.querySelector('#editor-game-dialog[open]') && document.activeElement.matches('[data-editor-details]')");
    }

    await call("Emulation.setDeviceMetricsOverride", { width: 1280, height: 720, deviceScaleFactor: 1, mobile: false });
    await navigate("/teammates/my-teams/");
    assert.equal(await evaluate("document.querySelectorAll('.teammates-participation-row').length"), 8);
    for (const label of ["Waiting for a reply", "Your place is confirmed", "Request declined",
                         "Request cancelled", "Left team", "Team archived"]) await heading(label);
    await navigate("/teammates/my-listings/");
    assert.equal(await evaluate("document.querySelectorAll('.teammates-listing-row').length"), 6);
    await heading("3 waiting requests");
    const edit = await evaluate(`[...document.querySelectorAll('.teammates-listing-row')]
        .find(row => row.innerText.includes('Greenhouse Keepers')).querySelector('a[href$="/edit/"]').pathname`);
    await navigate(edit);
    await click("[data-editor-next]");
    const savedTitle = await evaluate("document.querySelector('#id_title').value");
    await fill("#id_title", "Unsaved change");
    await click(".teammates-hero a");
    await until("document.querySelector('#id_title')?.value === 'Unsaved change'");
    await expectWarning(1);
    await fill("#id_title", savedTitle);
    await navigate("/teammates/my-listings/");
    assert.equal(warnings(), 1);
    await navigate(edit);
    await click("[data-editor-next]");
    await click("[data-editor-next]");
    await heading("The suggestion keeps all occupied teammate places.");
    await click("[data-review-setup]");
    await click("[data-apply-setup]");
    await heading("Suggestion applied");
    const occupied = await evaluate(`[...document.querySelectorAll('[data-position-row]:not([hidden])')]
        .map(row => row.querySelector('[data-role-select]').value).sort()`);
    assert.deepEqual(occupied, ["crafter", "farmer", "gatherer"]);
    await evaluate(`[...document.querySelectorAll('[data-position-row]:not([hidden])')]
        .find(row => row.querySelector('[data-role-select]').value === 'farmer')
        .querySelector('[data-remove-position]').click()`);
    await click("[data-editor-submit]");
    await heading("Keep enough places for the roles already taken by your teammates.");
    await click("[data-position-row]:not([hidden]) [data-role-finder] summary");
    discardNext();
    await click(".teammates-hero a");
    await expectWarning(2);
    await heading("3 waiting requests");
    progress("PASS H.10 primary account history, listings and occupied role protection on edit");

    await navigate("/teammates/create/");
    for (const [title, template, mode] of [
        ["Quiet Folio", "Puzzle demo template", "No verified team mode"],
        ["Uncharted Signal", "General team setup", "No verified team mode"],
        ["Tideglass Arena", "MOBA demo template", "Multiplayer"],
    ]) {
        await chooseGame(title);
        await checkGameDialog(title);
        await click("[data-editor-next]");
        await fill("#id_objective", "training");
        await fill("#id_title", "Preview only");
        await fill("#id_description", "Practice with a custom team.");
        await click("[data-editor-next]");
        await heading(template);
        assert.ok(await evaluate(`document.querySelector('[data-template-mode]').innerText.includes(${JSON.stringify(mode)})`));
        await click("[data-editor-back]");
        await click("[data-editor-back]");
    }
    progress("PASS H.10 single-player, missing metadata and confirmed multiplayer suggestions");
    await evaluate("history.back()");
    await expectWarning(3);
    await evaluate("location.reload()");
    await expectWarning(4);
    await call("Page.close");
    await expectWarning(5);
    discardNext();
    await click(".teammates-hero a");
    await expectWarning(6);
    await heading("3 waiting requests");
    await navigate("/teammates/create/");
    await activated("Choose a Game");
    await click("[data-editor-next]");
    await until("!document.querySelector('[data-editor-error]').hidden");
    assert.ok(await evaluate("document.activeElement.matches('[data-game-search][aria-invalid=true]')"));
    await chooseGame("Star Foundry");
    await checkGameDialog("Star Foundry");
    await until("document.querySelector('[data-preview-cover]').naturalWidth > 0");
    await click("[data-editor-next]");
    await activated("Choose Your Goal");
    await fill("#id_objective", "training");
    await click("[data-title-suggestions] button");
    assert.match(await evaluate("document.querySelector('#id_title').value"), /Star Foundry.*Training/);
    await fill("#id_title", "Chrome Team Editor Check");
    await fill("#id_mode", "co_op");
    await fill("#id_playstyle", "strategic");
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
    assert.equal(await evaluate("document.querySelector('#id_mode').value"), "co_op");
    assert.equal(await evaluate("document.querySelector('#id_playstyle').value"), "strategic");
    await until("document.querySelector('[data-preview-size]').textContent.includes('4 people') && " +
                "document.querySelector('[data-preview-roles]').textContent.includes('Builder')");
    assert.ok(await evaluate("document.documentElement.scrollWidth <= innerWidth"));
    await click("[data-editor-submit]");
    await heading("Your listing was sent for review");
    assert.equal(warnings(), 6);
    progress("PASS H.10.1 native warnings on edit, navigation, Back, reload and invalid POST, clean undo and submit");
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
