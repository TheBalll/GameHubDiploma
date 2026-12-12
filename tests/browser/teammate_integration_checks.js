const assert = require("node:assert/strict");

module.exports = async function checkIntegration({ call, evaluate, until, navigate, click, heading, submit, failNext, progress }) {
    const showPanel = async () => {
        await until("document.querySelector('[data-related-teams]') !== null && document.readyState === 'complete'");
        await evaluate("document.querySelector('[data-related-teams]').scrollIntoView({block: 'center'})");
    };
    const titles = () => evaluate("[...document.querySelectorAll('.teammates-card h3')].map(title => title.innerText)");
    const browse = "[data-related-teams] .teammates-results-bar a";
    async function checkLayout() {
        for (const [width, height] of [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]]) {
            await call("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
            await until(`innerWidth === ${width}`);
            const fits = await evaluate(`(() => {
                const panel = document.querySelector('.teammates-embedded');
                if (panel.querySelector('[data-related-retry]')?.getClientRects().length) return false;
                const bounds = panel.getBoundingClientRect();
                return bounds.left >= 0 && bounds.right <= innerWidth && panel.scrollWidth <= panel.clientWidth &&
                    [...panel.querySelectorAll('a, .teammates-card')].every(element => {
                        const rect = element.getBoundingClientRect();
                        return rect.width > 0 && rect.left >= bounds.left && rect.right <= bounds.right &&
                            element.scrollWidth <= element.clientWidth;
                    });
            })()`);
            assert.ok(fits, "Embedded layout at " + width + " on " + await evaluate("location.pathname"));
        }
    }

    await navigate("/library/");
    await checkLayout();
    await click(".teammates-library a");
    await until("location.pathname === '/teammates/my-games/' && document.readyState === 'complete'");
    await heading("10 teams found");
    const game = await evaluate(`[...document.querySelectorAll('.teammates-game-group h3 a')]
        .find(link => link.innerText === 'Star Foundry').pathname`);
    failNext("/teammates/related/game/");
    await click(`.teammates-game-group h3 a[href="${game}"]`);
    await showPanel();
    const fragment = await evaluate("document.querySelector('[data-related-teams]').dataset.relatedTeams");
    await heading("Could not load related demo teams");
    await click("[data-related-retry]");
    await heading("First Shift");
    assert.deepEqual(await titles(), ["Night Shift", "First Shift"]);
    await checkLayout();
    await click(browse);
    await until("location.search.startsWith('?game=') && document.readyState === 'complete'");
    await heading("2 teams found");
    await submit("Shift");
    await until("location.search.includes('q=Shift') && location.search.includes('game=')");
    assert.deepEqual(await titles(), ["Night Shift", "First Shift"]);
    await click('[aria-label="Remove Game filter: Star Foundry"]');
    await until("location.search === '?q=Shift'");
    progress("PASS H.6 library, game details, retry and exact game filter across AJAX navigation");

    await navigate("/communities/c/pleven/");
    await showPanel();
    await heading("There are no open demo team listings here yet");
    await navigate("/communities/c/sofia/");
    await showPanel();
    const latest = ["Station Design Lab", "River Route Scouts", "Puzzle Workshop"];
    await heading(latest[0]);
    assert.deepEqual(await titles(), latest);
    await checkLayout();
    await evaluate("window.previousPanel = document.querySelector('[data-related-teams]'); true");
    await click('[data-mosaic-game] form[action$="/save/"] button');
    await until("!window.previousPanel.isConnected");
    await showPanel();
    await heading(latest[0]);
    assert.deepEqual(await titles(), latest);
    await click(browse);
    await until("location.search.startsWith('?community=') && document.readyState === 'complete'");
    await heading("4 teams found");
    assert.deepEqual(await titles(), [...latest, "First Shift"]);
    progress("PASS H.6 empty community, AJAX refresh, limited preview, scoped results and five desktop sizes");

    await call("Network.clearBrowserCookies");
    await navigate(game);
    assert.equal(await evaluate("document.querySelector('[data-related-teams]') === null"), true);
    await navigate(fragment, 404);
    progress("PASS H.6 guest game details and denied private fragment after session loss");
};
