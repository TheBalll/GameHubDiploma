const assert = require("node:assert/strict");

const sizes = [[1280, 720], [1366, 768], [1440, 900], [1920, 1080], [2560, 1440]];

// Run in the browser so the checks use the actual fonts, CSS and native controls.
function pageIssues() {
    const issues = [];
    const panel = document.querySelector(".teammates-page");
    if (document.documentElement.scrollWidth > innerWidth) issues.push("page overflow");
    const boxes = ".teammates-panel, .teammates-card, .teammates-button, .teammates-hero, .teammates-listing-row, " +
        ".teammates-role-group, .teammates-tabs, .teammates-role-search, h1, h2, h3, .teammates-description";
    for (const node of panel.querySelectorAll(boxes)) {
        if (!node.getClientRects().length || !node.clientWidth) continue;
        // Font descenders can extend below a line box with visible overflow.
        const cropsText = ["hidden", "clip"].includes(getComputedStyle(node).overflowY);
        if (node.scrollWidth > node.clientWidth + 1 || (cropsText && node.scrollHeight > node.clientHeight + 1)) {
            issues.push("clipped " + (node.className || node.tagName) + " at " + node.clientWidth + "x" + node.clientHeight +
                " for content " + node.scrollWidth + "x" + node.scrollHeight);
        }
    }
    for (const field of panel.querySelectorAll("input, select, textarea")) {
        if (field.getClientRects().length && !field.labels?.length && !field.hasAttribute("aria-label")) {
            issues.push("missing label " + field.id);
        }
    }
    if ([...panel.querySelectorAll("[hidden]")].some(node => node.getClientRects().length)) {
        issues.push("visible hidden element");
    }
    return issues;
}

function contrastSamples() {
    function luminance(rgb) {
        const channels = rgb.match(/\d+/g).slice(0, 3).map(value => value / 255)
            .map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
        return channels[0] * 0.2126 + channels[1] * 0.7152 + channels[2] * 0.0722;
    }
    return [".teammates-card-link", ".teammates-status", ".teammates-tags span", ".teammates-card-game",
        ".teammates-card-goal", ".teammates-role-selection strong", ".teammates-filters label"].map(selector => {
        let node = document.querySelector(selector);
        const text = luminance(getComputedStyle(node).color);
        while (getComputedStyle(node).backgroundColor === "rgba(0, 0, 0, 0)") node = node.parentElement;
        const background = luminance(getComputedStyle(node).backgroundColor);
        return (Math.max(text, background) + 0.05) / (Math.min(text, background) + 0.05);
    });
}

module.exports = async function checkPresentation({ call, evaluate, until, navigate, click, heading, submit, signIn, progress }) {
    async function layout(name) {
        for (const [width, height] of sizes) {
            await call("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
            await until(`innerWidth === ${width} && innerHeight === ${height}`);
            const issues = await evaluate(`(${pageIssues})()`);
            assert.deepEqual(issues, [], name + " at " + width + " — " + issues.join(", "));
        }
    }

    await signIn("Demo Player 01", "/teammates/");
    await call("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
    await until("matchMedia('(prefers-reduced-motion: reduce)').matches");
    assert.ok(await evaluate(`[...document.querySelectorAll('.teammates-card, .teammates-button, .teammates-page summary')]
        .every(node => getComputedStyle(node).transitionDuration === '0s' && getComputedStyle(node).animationName === 'none')`));
    const ratios = await evaluate(`(${contrastSamples})()`);
    assert.ok(Math.min(...ratios) >= 4.5, JSON.stringify(ratios));
    await click("[data-team-advanced] summary");
    await click("[data-role-finder] summary");
    await click("[data-all-roles]");
    await layout("Expanded filters");
    progress("PASS H.9 reduced motion, field labels, expanded filters and seven contrast samples (minimum " +
        Math.min(...ratios).toFixed(2) + ":1)");
    await call("Emulation.setEmulatedMedia", { features: [] });

    await submit("No such team name");
    await heading("No matching demo teams");
    await layout("Empty results");
    await click(".teammates-empty a");
    await heading("15 teams found");
    await navigate("/teammates/my-games/");
    await layout("Teams for My Games");
    await navigate("/teammates/my-teams/");
    await layout("My Teams");
    await navigate("/teammates/my-listings/");
    await layout("My Listings");
    progress("PASS H.9 empty results, clear filters and management pages at five desktop sizes");

    await navigate("/teammates/?q=First+Shift");
    // Stress the layout without changing saved listings or requesting an external image.
    await evaluate(`document.querySelector('.teammates-card h3').textContent = 'W'.repeat(100);
        document.querySelector('[data-team-art]').src = 'data:image/png;base64,AAAA'; true`);
    await until("document.querySelector('[data-team-art]').hidden");
    assert.ok(await evaluate("document.querySelector('.teammates-card-monogram').innerText.trim().length > 0"));
    await layout("Long card title");
    await click(".teammates-card-link");
    await heading("Places on this team");
    await evaluate(`document.querySelector('#teammates-heading').textContent = 'W'.repeat(100);
        document.querySelector('.teammates-description').textContent = 'LongDescription'.repeat(100);
        document.querySelector('[data-team-art]').src = 'data:image/png;base64,AAAA'; true`);
    await until("document.querySelector('[data-team-art]').hidden");
    await click(".teammates-fit-settings summary");
    await layout("Long description and missing cover");
    const gap = await evaluate(`document.querySelector('.teammates-management').getBoundingClientRect().top -
        document.querySelector('.teammates-composition').getBoundingClientRect().bottom`);
    assert.ok(gap >= 0 && gap <= 30, "Participation controls separated from the team");
    progress("PASS H.9 100-character title, 1500-character description and broken covers at five desktop sizes");
};
