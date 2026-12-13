(() => {
    const back = document.querySelector("[data-team-back]");
    const fragment = document.querySelector("[data-team-fragment]");
    const scope = (back || fragment).dataset.scope;
    const key = "teammates.return";
    const lifetime = 15 * 60 * 1000;

    // Only pass display settings and the public filter URL between two pages in this tab.
    // The server rechecks access and renders each batch. Fit answers stay on the server.
    function read() {
        try {
            const item = JSON.parse(sessionStorage.getItem(key));
            if (item?.scope === scope && item.expires > Date.now()) return item;
            sessionStorage.removeItem(key);
        } catch { /* Storage is optional. Browser history still works. */ }
    }

    function write(item) {
        try {
            if (item) sessionStorage.setItem(key, JSON.stringify(item));
            else sessionStorage.removeItem(key);
        } catch { /* Leave the regular navigation links usable. */ }
    }

    const saved = read();
    if (back) {
        const item = history.state?.returnTo || saved;
        if (item?.team !== location.pathname || item.scope !== scope || item.expires <= Date.now() ||
            ![back.dataset.discover, back.dataset.mine].includes(item.path)) return;
        history.replaceState({ ...history.state, returnTo: item }, "");
        const link = document.createElement("a");
        const url = new URL(item.path, location.origin);
        url.search = item.search;
        link.href = url.href;
        link.textContent = item.path === back.dataset.mine ? "Back to Teams for My Games" : "Back to Discover Teams";
        link.addEventListener("click", () => write({ ...item, returning: true }));
        back.replaceChildren(link);
        write(null);
        // A comparison returns to this detail page after its POST.
        document.querySelector("#team-fit")?.addEventListener("submit", () => write(item));
        document.querySelector("#team-fit a")?.addEventListener("click", () => write(item));
        return;
    }

    history.scrollRestoration = "manual";
    const initial = history.state?.teams;
    const returning = saved?.returning && saved.path === location.pathname && saved.search === location.search;
    if (saved) write(null);

    function capture() {
        const panel = document.querySelector("[data-team-filters]");
        if (!panel) return;
        const state = {
            scope, y: scrollY, top: panel.scrollTop, advanced: panel.querySelector("[data-team-advanced]").open,
            page: Number(document.querySelector(".teammates-results").dataset.page),
        };
        history.replaceState({ ...history.state, teams: state }, "");
        return state;
    }

    let timer;
    function rememberPosition() {
        clearTimeout(timer);
        timer = setTimeout(() => {
            if (document.querySelector('[data-team-results][aria-busy="false"]')) capture();
        }, 150);
    }
    addEventListener("scroll", rememberPosition, { passive: true });
    fragment.querySelector("[data-team-advanced]").addEventListener("toggle", rememberPosition);
    addEventListener("popstate", () => clearTimeout(timer));
    addEventListener("pagehide", () => clearTimeout(timer));

    document.addEventListener("click", event => {
        const link = event.target.closest("[data-team-results] .teammates-card a");
        if (!link || event.defaultPrevented) return;
        const params = new URLSearchParams();
        const form = fragment.querySelector("[data-team-filters]");
        for (const [name, value] of new URLSearchParams(location.search)) {
            const field = form.elements.namedItem(name);
            if (name === "fit" && /^[\w-]{24}$/.test(value)) params.set(name, value);
            else if (field && field.type !== "submit" && !name.startsWith("fit-") && name !== "csrfmiddlewaretoken") {
                params.set(name, value);
            }
        }
        const search = params.size ? "?" + params.toString() : "";
        write({ path: location.pathname, search, team: link.pathname, scope, state: capture(), expires: Date.now() + lifetime });
    });

    window.teammateNavigation = {
        scope, capture, initial: returning ? saved.state : initial?.scope === scope ? initial : null,
    };
})();
