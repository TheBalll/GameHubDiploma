(() => {
    const root = document.querySelector("[data-team-discovery]");
    if (!root) return;

    const results = root.querySelector("[data-team-results]");
    const announcement = root.querySelector("[data-team-announcement]");
    const feedback = root.querySelector("[data-team-error]");
    const roleData = JSON.parse(document.getElementById("teammate-role-data").textContent);
    let activeRequest;
    let retry;
    let displayedURL = location.href;

    function setupRoles() {
        const finder = results.querySelector("[data-role-finder]");
        const select = results.querySelector("[data-role-select]");
        const search = finder.querySelector("[data-role-search]");
        const suggestions = finder.querySelector("[data-role-suggestions]");
        const resultsList = finder.querySelector("[data-role-results]");
        const description = finder.querySelector("[data-role-description]");
        const allButton = finder.querySelector("[data-all-roles]");
        let showAll = false;

        function indicateRole() {
            for (const button of finder.querySelectorAll("[data-pick-role]")) {
                button.setAttribute("aria-pressed", String(button.dataset.pickRole === select.value));
            }
            description.textContent = roleData[select.value]?.[1] || "";
            description.hidden = !description.textContent;
        }

        function updateList() {
            const term = search.value.trim().toLowerCase();
            resultsList.hidden = !showAll && !term;
            suggestions.hidden = Boolean(term);
            finder.querySelector("[data-role-summary]").hidden = Boolean(term);
            allButton.setAttribute("aria-expanded", String(!resultsList.hidden));
            resultsList.replaceChildren();
            if (!resultsList.hidden) {
                for (const option of select.options) {
                    if (!option.value || !`${option.text} ${roleData[option.value]?.[1] || ""}`.toLowerCase().includes(term)) continue;
                    const button = document.createElement("button");
                    button.type = "button";
                    button.dataset.pickRole = option.value;
                    button.textContent = option.text;
                    resultsList.append(button);
                }
                if (!resultsList.children.length) resultsList.textContent = "No roles found. Try a different name.";
            }
            indicateRole();
        }

        finder.hidden = false;
        select.addEventListener("change", indicateRole);
        search.addEventListener("input", updateList);
        search.addEventListener("keydown", event => {
            if (event.key === "Enter") event.preventDefault();
        });
        allButton.addEventListener("click", () => {
            if (search.value) search.value = "";
            showAll = !showAll;
            updateList();
        });
        finder.addEventListener("click", event => {
            const button = event.target.closest("[data-pick-role]");
            if (button) {
                select.value = button.dataset.pickRole;
                indicateRole();
            }
        });
        indicateRole();
        for (const image of results.querySelectorAll("[data-team-art]")) {
            if (image.complete && !image.naturalWidth) image.hidden = true;
        }
    }

    async function load(url, mode, focusName) {
        activeRequest?.abort();
        const controller = new AbortController();
        activeRequest = controller;
        retry = undefined;
        feedback.hidden = true;
        results.setAttribute("aria-busy", "true");
        announcement.textContent = "Loading teams…";
        try {
            const response = await fetch(url, { headers: { "X-Teammates-Fragment": "1" }, signal: controller.signal });
            if (activeRequest !== controller) return;
            if (response.status === 404 && mode === "restore") {
                location.reload();
                return;
            }
            if (!response.ok || response.redirected) throw new Error("Unavailable");
            const documentFragment = new DOMParser().parseFromString(await response.text(), "text/html");
            const replacement = documentFragment.querySelector("[data-team-fragment]");
            if (activeRequest !== controller) return;
            if (!replacement) throw new Error("Missing results");
            const advancedOpen = results.querySelector("[data-team-advanced]")?.open;
            results.replaceChildren(replacement);
            if (advancedOpen && mode === "push" && url.search) results.querySelector("[data-team-advanced]").open = true;
            results.hidden = false;
            setupRoles();
            if (mode === "push" && url.href !== location.href) history.pushState(null, "", url);
            displayedURL = url.href;
            announcement.textContent = results.querySelector("[data-team-count]").textContent;
            if (mode === "push") {
                const heading = results.querySelector("#team-results-heading");
                heading.tabIndex = -1;
                const field = focusName && results.querySelector("form").elements.namedItem(focusName);
                (field || heading).focus({ preventScroll: true });
                if (!field) heading.scrollIntoView({ block: "nearest" });
            }
        } catch (error) {
            if (activeRequest !== controller) return;
            results.hidden = mode === "restore" && (displayedURL !== url.href || results.hidden);
            feedback.querySelector("[data-team-error-text]").textContent = "Teams could not be loaded. Check your connection and try again.";
            feedback.hidden = false;
            announcement.textContent = "";
            retry = () => load(url, mode, focusName);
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
        const url = new URL(event.target.action);
        for (const [name, value] of new FormData(event.target)) {
            const selection = value.trim();
            if (selection && !(name === "sort" && selection === "newest")) url.searchParams.set(name, selection);
        }
        load(url, "push", document.activeElement?.name);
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
    setupRoles();
})();
