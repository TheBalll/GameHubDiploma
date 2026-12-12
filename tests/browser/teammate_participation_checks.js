const assert = require("node:assert/strict");

module.exports = async function checkParticipation({ evaluate, until, navigate, click, heading, signIn, progress }) {
    const action = selector => `[data-participation-form][action$="/${selector}/"] button`;
    const submitRole = async role => {
        await evaluate(`document.querySelector('#team-request-role').value = ${JSON.stringify(role)}; true`);
        await click(".teammates-participation-form button");
        await until("location.pathname === '/teammates/my-teams/'");
        await heading("Your request is waiting for the organizer's reply");
    };

    await navigate("/teammates/?q=First+Shift");
    await click(".teammates-card-link");
    await heading("Your participation");
    const teamPath = await evaluate("location.pathname");
    assert.match(teamPath, /^\/teammates\/\d+\/$/);
    await submitRole("builder");
    await click(action("withdraw"));
    await until("document.querySelector('.teammates-participation-pill[data-state=cancelled]') !== null");
    await heading("Your request is no longer waiting");
    await navigate(teamPath);
    await submitRole("resource_manager");
    await signIn("Demo Observer", teamPath);
    await submitRole("resource_manager");
    progress("PASS H.5 synthetic request, withdrawal and pending activity");

    await signIn("Demo Organizer", teamPath);
    await heading("Participation requests");
    await until("document.querySelectorAll('#team-requests form[action$=\"/accept/\"]').length === 2");
    const stale = await evaluate(`(() => {
        const form = document.querySelector('[aria-label="Accept request from Demo Observer"]').form;
        return {url: form.action, csrf: form.elements.csrfmiddlewaretoken.value};
    })()`);
    await click('[aria-label="Accept request from Demo Player 01"]');
    await heading("The request was accepted and the place is confirmed");
    await heading("This role is full");
    await until("!document.querySelector('[aria-label=\"Accept request from Demo Observer\"]')");
    const conflict = await evaluate(`(async () => {
        const response = await fetch(${JSON.stringify(stale.url)}, {method: 'POST', headers: {'X-CSRFToken': ${JSON.stringify(stale.csrf)}}});
        return { status: response.status, explained: (await response.text()).includes('last place for this role was taken') };
    })()`);
    assert.deepEqual(conflict, { status: 409, explained: true });
    await click('[aria-label="Decline request from Demo Observer"]');
    await heading("The request was declined");
    await signIn("Demo Observer", "/teammates/my-teams/");
    await until("document.querySelector('.teammates-participation-pill[data-state=rejected]') !== null");
    await heading("Request declined");
    progress("PASS H.5 organizer decisions, stale acceptance and role-specific capacity");

    await signIn("Demo Player 01", "/teammates/my-teams/");
    await until("document.querySelector('.teammates-participation-pill[data-state=accepted]') !== null");
    await heading("Your place is confirmed");
    await click(".teammates-leave summary");
    await until("document.querySelector('.teammates-leave').open");
    await click(action("leave"));
    await heading("You left the team and released your place");
    await until("document.querySelector('.teammates-participation-pill[data-state=left]') !== null");
    await navigate(teamPath);
    await until("[...document.querySelector('#team-request-role').options].some(option => option.value === 'resource_manager')");
    assert.ok(await evaluate("document.documentElement.scrollWidth <= innerWidth"));
    progress("PASS H.5 leave confirmation, history and released place");
};
