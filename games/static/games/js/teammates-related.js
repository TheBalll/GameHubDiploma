(() => {
    const selector = "[data-related-teams]";
    const panels = new Set();
    const requests = new WeakMap();

    function announce(panel, message) {
        const status = panel.querySelector("[data-related-status]");
        status.hidden = !message;
        status.textContent = message;
    }

    async function load(panel) {
        if (requests.has(panel)) return;
        const controller = new AbortController();
        requests.set(panel, controller);
        const content = panel.querySelector("[data-related-content]");
        const retry = panel.querySelector("[data-related-retry]");
        content.setAttribute("aria-busy", "true");
        retry.hidden = true;
        announce(panel, "Loading demo teams…");
        try {
            const response = await fetch(panel.dataset.relatedTeams, {
                headers: { Accept: "text/html" }, cache: "no-store", signal: controller.signal,
            });
            if (requests.get(panel) !== controller || !panel.isConnected) return;
            if (response.status === 403 || response.status === 404) {
                announce(panel, "Related teams are unavailable in this session.");
                return;
            }
            if (!response.ok || response.redirected) throw new Error("Unavailable");
            const parsed = new DOMParser().parseFromString(await response.text(), "text/html");
            const cards = parsed.querySelector("[data-related-cards]");
            if (!cards) throw new Error("Missing team cards");
            if (requests.get(panel) !== controller || !panel.isConnected) return;
            content.replaceChildren(cards);
            announce(panel, "");
        } catch (error) {
            if (requests.get(panel) !== controller || error.name === "AbortError") return;
            announce(panel, "Could not load related demo teams. Check your connection and try again.");
            retry.hidden = false;
        } finally {
            if (requests.get(panel) === controller) {
                requests.delete(panel);
                content.setAttribute("aria-busy", "false");
            }
        }
    }

    const observer = "IntersectionObserver" in window ? new IntersectionObserver(records => {
        for (const { target, isIntersecting } of records) {
            if (!isIntersecting || !target.isConnected) continue;
            observer.unobserve(target);
            load(target);
        }
    }) : null;

    function refresh() {
        for (const panel of panels) {
            if (panel.isConnected) continue;
            observer?.unobserve(panel);
            requests.get(panel)?.abort();
            requests.delete(panel);
            panels.delete(panel);
        }
        for (const panel of document.querySelectorAll(selector)) {
            if (panels.has(panel)) continue;
            panels.add(panel);
            panel.querySelector("[data-related-retry]").addEventListener("click", () => load(panel));
            panel.addEventListener("error", event => {
                if (event.target.matches?.("[data-team-art]")) event.target.hidden = true;
            }, true);
            if (observer) observer.observe(panel);
            else load(panel);
        }
    }

    const communityFragment = document.querySelector("[data-community-fragment]");
    if (communityFragment) new MutationObserver(refresh).observe(communityFragment, { childList: true });
    addEventListener("pagehide", event => {
        if (!event.persisted) return;
        for (const panel of panels) {
            observer?.unobserve(panel);
            requests.get(panel)?.abort();
            requests.delete(panel);
            const content = panel.querySelector("[data-related-content]");
            content.replaceChildren();
            content.setAttribute("aria-busy", "false");
            panel.querySelector("[data-related-retry]").hidden = true;
            announce(panel, "");
        }
    });
    addEventListener("pageshow", event => {
        if (!event.persisted) return;
        for (const panel of panels) {
            if (observer) observer.observe(panel);
            else load(panel);
        }
    });
    refresh();
})();
