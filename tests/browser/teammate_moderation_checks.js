const assert = require("node:assert/strict");

module.exports = async function checkModeration({ call, evaluate, until, navigate, click, heading, submit, signIn, progress }) {
    await signIn("Demo Player 01", "/teammates/");
    await submit("Cloud");
    await heading("The Sky Gardeners");
    await until("document.querySelector('[data-team-results]').getAttribute('aria-busy') === 'false'");
    await click(".teammates-card-link");
    await heading("Places on this team");
    const path = await evaluate("location.pathname");
    await click(".teammates-report summary");
    await evaluate("document.querySelector('.teammates-report select').value = 'spam'; true");
    await click(".teammates-report button");
    await heading("You reported this version");
    assert.equal(await evaluate("document.querySelectorAll('.teammates-report button').length"), 0);
    progress("PASS H.8 reporting and duplicate prevention");

    await signIn("Demo Moderator", "/admin/games/teamreport/");
    await click("#result_list tbody th a");
    await heading("Review report");
    await heading("The Sky Gardeners");
    assert.ok(await evaluate("document.documentElement.scrollWidth <= innerWidth"));
    await click("button[name=decision][value=upheld]");
    await heading("Your moderation decision was recorded");
    await navigate(path, 404);
    await signIn("Demo Organizer", path);
    await heading("Needs changes");
    await navigate(path + "edit/");
    await click("[data-editor-next]");
    await evaluate("document.querySelector('#id_title').value = 'Sky Garden Workshop'; true");
    await click("[data-editor-next]");
    await click("[data-editor-submit]");
    await heading("Your listing was sent for review");
    await heading("Under review");
    progress("PASS H.8 upheld report hides listing and organizer resubmits for review");

    await signIn("Demo Moderator", "/admin/games/teamlisting/");
    await navigate("/admin/games/teamlisting/?moderation_status__exact=pending&q=Workshop");
    await heading("Sky Garden Workshop");
    await click(`#result_list a[href^='/admin/games/teamlisting/${path.split("/")[2]}/change/']`);
    await heading("Review listing");
    await heading("Sky Garden Workshop");
    await click("button[name=decision][value=approved]");
    await heading("Your moderation decision was recorded");
    await signIn("Demo Player 01", path);
    await heading("Sky Garden Workshop");
    await heading("Report listing");
    progress("PASS H.8 filtered admin queue, approval and visibility of the new version");

    await navigate("/teammates/");
    await call("Network.clearBrowserCookies");
    await submit("Cloud");
    await heading("This demo session is unavailable");
    assert.ok(await evaluate("!document.querySelector('[data-team-retry]').getClientRects().length"));
    assert.equal(await evaluate("document.querySelector('[data-team-results]').childElementCount"), 0);
    progress("PASS H.8 expired session clears protected search results");
};
