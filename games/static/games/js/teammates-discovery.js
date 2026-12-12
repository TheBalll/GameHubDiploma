(() => {
    const root = document.querySelector("[data-team-discovery]");
    if (!root) return;

    const results = root.querySelector("[data-team-results]");
    const announcement = root.querySelector("[data-team-announcement]");
    const feedback = root.querySelector("[data-team-error]");
    let activeRequest;
    let retry;
    let displayedURL = location.href;

    function setupResults() {
        window.teammateRoles.setup(results);
        for (const image of results.querySelectorAll("[data-team-art]")) {
            if (image.complete && !image.naturalWidth) image.hidden = true;
        }
    }

    async function load(url, mode, focusName, comparison) {
        activeRequest?.abort();
        const controller = new AbortController();
        activeRequest = controller;
        retry = undefined;
        feedback.hidden = true;
        results.setAttribute("aria-busy", "true");
        announcement.textContent = "Loading teams…";
        try {
            const response = await fetch(comparison?.action || url, {
                headers: { "X-Teammates-Fragment": "1" }, signal: controller.signal, cache: "no-store",
                ...(comparison ? { method: "POST", body: comparison.data } : {}),
            });
            if (activeRequest !== controller) return;
            if (response.status === 403 || response.status === 404) {
                results.replaceChildren();
                announcement.textContent = "";
                feedback.querySelector("[data-team-error-text]").textContent = "This demo session is unavailable. Sign in again to continue.";
                feedback.querySelector("[data-team-retry]").hidden = true;
                feedback.hidden = false;
                feedback.scrollIntoView({ block: "nearest" });
                return;
            }
            const destination = new URL(response.url);
            if (!response.ok || destination.origin !== location.origin || destination.pathname !== url.pathname ||
                response.redirected !== Boolean(comparison)) throw new Error("Unavailable");
            const documentFragment = new DOMParser().parseFromString(await response.text(), "text/html");
            const replacement = documentFragment.querySelector("[data-team-fragment]");
            if (activeRequest !== controller) return;
            if (!replacement) throw new Error("Missing results");
            const advancedOpen = results.querySelector("[data-team-advanced]")?.open;
            results.replaceChildren(replacement);
            if (advancedOpen && mode === "push" && url.search) results.querySelector("[data-team-advanced]").open = true;
            results.hidden = false;
            setupResults();
            if (mode === "push" && destination.href !== location.href) history.pushState(null, "", destination);
            displayedURL = destination.href;
            announcement.textContent = results.querySelector("[data-team-count]").textContent;
            if (mode === "push") {
                const heading = results.querySelector("#team-results-heading");
                heading.tabIndex = -1;
                const field = focusName && focusName !== "compare" && results.querySelector("form").elements.namedItem(focusName);
                (field || heading).focus({ preventScroll: true });
                if (!field) heading.scrollIntoView({ block: "nearest" });
            }
        } catch (error) {
            if (activeRequest !== controller) return;
            results.hidden = mode === "restore" && (displayedURL !== url.href || results.hidden);
            feedback.querySelector("[data-team-error-text]").textContent = "Teams could not be loaded. Check your connection and try again.";
            feedback.hidden = false;
            feedback.scrollIntoView({ block: "nearest" });
            announcement.textContent = "";
            feedback.querySelector("[data-team-retry]").hidden = false;
            retry = () => load(url, mode, focusName, comparison);
        } finally {
            if (activeRequest === controller) {
                activeRequest = undefined;
                results.setAttribute("aria-busy", "false");
            }
        }
    }

    root.addEventListener("error", event => {
        if (event.target.matches?.("[data-team-art]")) event.target.hidden = true;
    }, true);
    root.addEventListener("submit", event => {
        if (!event.target.matches("[data-team-filters]")) return;
        event.preventDefault();
        const url = new URL(event.target.dataset.browseUrl, location.origin);
        const data = new FormData(event.target, event.submitter);
        let comparison;
        for (const [name, value] of data) {
            if (name === "csrfmiddlewaretoken") continue;
            const selection = value.trim();
            if (name.startsWith("fit-") || name === "compare") {
                if (selection) comparison = { action: event.target.action, data };
                continue;
            }
            if (selection && !(name === "sort" && selection === "newest")) url.searchParams.set(name, selection);
        }
        load(url, "push", document.activeElement?.name, comparison);
    });
    root.addEventListener("click", event => {
        const link = event.target.closest("a[data-team-nav]");
        if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        load(new URL(link.href), "push");
    });
    feedback.querySelector("[data-team-retry]").addEventListener("click", () => retry?.());
    addEventListener("popstate", () => load(new URL(location.href), "restore"));
    addEventListener("pagehide", event => {
        if (event.persisted) results.hidden = true;
        activeRequest?.abort();
        activeRequest = undefined;
    });
    addEventListener("pageshow", event => {
        if (event.persisted) load(new URL(location.href), "restore");
    });
    setupResults();
})();
