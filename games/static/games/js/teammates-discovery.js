(() => {
    const root = document.querySelector("[data-team-discovery]");
    if (!root || !window.teammateNavigation || !window.teammateRoles) return;

    const navigation = window.teammateNavigation;
    const results = root.querySelector("[data-team-results]");
    const announcement = root.querySelector("[data-team-announcement]");
    const feedback = root.querySelector("[data-team-error]");
    const retryButton = feedback.querySelector("[data-team-retry]");
    const form = root.querySelector("[data-team-filters]");
    const quick = form.querySelector("[data-open-only]");
    const advanced = form.querySelector("[data-team-advanced]");
    const places = form.elements.places;
    const search = form.elements.q;
    const base = new URL(form.dataset.browseUrl, location.origin);
    const observer = typeof IntersectionObserver === "function" ? new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting && entry.target === more())) loadMore();
    }, { rootMargin: "0px 0px 220px" }) : null;

    let section = root.querySelector(".teammates-results");
    const more = () => section.querySelector("[data-team-more]");
    let next;
    let active;
    let timer;
    let retry;
    let restoring;
    let denied = false;
    let fitChanged = false;

    function cancel() {
        clearTimeout(timer);
        observer?.disconnect();
        active?.abort();
        active = retry = restoring = null;
        feedback.hidden = true;
        results.setAttribute("aria-busy", "false");
    }

    function unavailable() {
        cancel();
        denied = true;
        results.replaceChildren();
        announcement.textContent = "";
        feedback.querySelector("[data-team-error-text]").textContent = "This demo session is unavailable. Sign in again to continue.";
        retryButton.hidden = true;
        feedback.hidden = false;
        feedback.scrollIntoView({ block: "nearest" });
    }

    function syncFields(incoming) {
        for (const control of form.elements) {
            if (!control.name || control.type === "submit" || control.name === "csrfmiddlewaretoken") continue;
            const source = incoming.elements.namedItem(control.name);
            if (!source && control.name === "game") {
                control.remove();
                continue;
            }
            if (!source || control.value === source.value) continue;
            control.value = source.value;
            if (control.matches("[data-role-select]")) control.dispatchEvent(new Event("change"));
        }
        if (incoming.elements.game && !form.elements.game) form.append(incoming.elements.game);
        quick.checked = Boolean(places.value);
    }

    function updateFilters(incoming, sync) {
        if (sync) syncFields(incoming);
        const pickers = incoming.querySelectorAll("[data-role-suggestions]");
        form.querySelectorAll("[data-role-suggestions]").forEach((list, i) => {
            if (list.contains(document.activeElement) || list.textContent === pickers[i].textContent) return;
            list.replaceChildren(...pickers[i].childNodes);
            list.closest("[data-role-picker]").querySelector("select").dispatchEvent(new Event("change"));
        });
        // Refresh validation messages without replacing the search field or role picker.
        form.querySelectorAll(".errorlist").forEach(error => error.remove());
        for (const error of incoming.querySelectorAll(".errorlist")) {
            const field = error.parentElement.querySelector("[name]");
            const target = field && form.elements.namedItem(field.name);
            if (target) target.parentElement.append(error);
            else form.querySelector(".teammates-fit-settings").prepend(error);
        }
        if (form.querySelector(".teammates-fit-settings .errorlist")) form.querySelector(".teammates-fit-settings").open = true;
    }

    function appendPage(page) {
        const ids = new Set([...section.querySelectorAll("[data-team-id]")].map(card => card.dataset.teamId));
        for (const card of page.querySelectorAll("[data-team-id]")) {
            if (ids.has(card.dataset.teamId)) card.remove();
            else ids.add(card.dataset.teamId);
        }
        for (const group of page.querySelectorAll("[data-group]")) {
            if (!group.querySelector("[data-team-id]")) continue;
            const existing = section.querySelector('[data-group="' + group.dataset.group + '"]');
            if (existing) existing.querySelector(".teammates-grid").append(...group.querySelectorAll("[data-team-id]"));
            else section.querySelector(".teammates-pagination").before(group);
        }
        const grid = section.querySelector(":scope > .teammates-grid");
        if (grid) grid.append(...page.querySelectorAll("[data-team-id]"));
        section.dataset.page = page.dataset.page;
        section.dataset.total = page.dataset.total;
        section.querySelector("[data-team-count]").textContent = page.querySelector("[data-team-count]").textContent;
    }

    function finishPage(page) {
        const link = page.querySelector("[data-next-page]");
        next = link ? new URL(link.getAttribute("href"), location.origin) : null;
        section.querySelector(".teammates-pagination")?.setAttribute("hidden", "");
        for (const image of section.querySelectorAll("[data-team-art]")) {
            if (image.complete && !image.naturalWidth) image.hidden = true;
        }
        const footer = more();
        footer.hidden = section.dataset.total === "0";
        footer.querySelector("button").hidden = !next;
        footer.querySelector("button").textContent = "Load more teams";
        footer.querySelector("button").disabled = false;
        footer.querySelector("[data-more-status]").textContent = next ? "" : "All teams loaded";
        if (restoring && next && Number(section.dataset.page) < restoring.page) {
            loadMore();
            return;
        }
        if (restoring) {
            advanced.open = restoring.advanced;
            form.scrollTop = restoring.top;
            window.scrollTo(0, restoring.y);
            restoring = null;
        }
        navigation.capture();
        if (next) observer?.observe(footer);
    }

    async function load(url, mode, comparison) {
        if (denied || active || url.origin !== base.origin || url.pathname !== base.pathname) return;
        const append = mode === "append";
        const controller = new AbortController();
        active = controller;
        observer?.disconnect();
        feedback.hidden = true;
        retry = null;
        results.setAttribute("aria-busy", "true");
        if (append) {
            more().querySelector("[data-more-status]").textContent = "Loading more teams…";
            more().querySelector("button").disabled = true;
        } else announcement.textContent = comparison ? "Checking preferences…" : "Loading teams…";
        try {
            const response = await fetch(comparison ? form.action : url, {
                headers: { "X-Teammates-Fragment": "1" }, signal: controller.signal, cache: "no-store",
                ...(comparison ? { method: "POST", body: comparison } : {}),
            });
            if (active !== controller) return;
            if ([401, 403, 404].includes(response.status)) return unavailable();
            const destination = new URL(response.url);
            if (!response.ok || destination.origin !== base.origin || destination.pathname !== base.pathname ||
                response.redirected !== Boolean(comparison)) throw new Error("Unavailable");
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            if (active !== controller) return;
            const fragment = doc.querySelector("[data-team-fragment]");
            const page = fragment?.querySelector(".teammates-results");
            if (!page) throw new Error("Missing results");
            if (fragment.dataset.scope !== navigation.scope) return unavailable();

            if (append) {
                if (Number(page.dataset.page) !== Number(section.dataset.page) + 1 ||
                    page.dataset.total !== section.dataset.total || fragment.querySelector(".teammates-fit-settings .errorlist")) {
                    cancel();
                    return load(new URL(location.href), "restore");
                }
                appendPage(page);
            } else {
                if (mode !== "restore" && destination.href !== location.href) {
                    navigation.capture();
                    history.pushState(null, "", destination);
                }
                fitChanged = false;
                updateFilters(fragment.querySelector("form"), mode !== "filter");
                section.replaceWith(page);
                section = page;
                section.hidden = false;
                if (!restoring && section.getBoundingClientRect().top < 78) section.scrollIntoView({ block: "start" });
                if (mode === "link" && document.activeElement === document.body) {
                    const heading = section.querySelector("#team-results-heading");
                    heading.tabIndex = -1;
                    heading.focus({ preventScroll: true });
                }
            }
            announcement.textContent = section.querySelector("[data-team-count]").textContent;
            results.setAttribute("aria-busy", "false");
            active = null;
            finishPage(page);
        } catch {
            if (active !== controller) return;
            active = null;
            results.setAttribute("aria-busy", "false");
            announcement.textContent = "";
            if (append) {
                more().querySelector("[data-more-status]").textContent = "Could not load more teams. Check your connection.";
                const button = more().querySelector("button");
                button.textContent = "Try again";
                button.disabled = false;
            } else {
                feedback.querySelector("[data-team-error-text]").textContent = "Teams could not be loaded. Check your connection and try again.";
                feedback.hidden = false;
                feedback.scrollIntoView({ block: "nearest" });
                retry = () => load(url, mode, comparison);
            }
        }
    }

    function loadMore() {
        if (next && !active && !retry) load(next, "append");
    }

    function clearStaleComparison() {
        for (const card of section.querySelectorAll("[data-team-id]")) {
            card.querySelector(".teammates-fit-result")?.remove();
            for (const link of card.querySelectorAll("a[href]")) {
                const url = new URL(link.href);
                for (const key of [...url.searchParams.keys()]) {
                    if (key === "fit" || key === "compare" || key.startsWith("fit-")) url.searchParams.delete(key);
                }
                if (url.href !== link.href) link.href = url.href;
            }
        }
        announcement.textContent = "Checking preferences…";
        results.setAttribute("aria-busy", "true");
    }

    function filter(debounce = false, compare = false) {
        cancel();
        next = null;
        more().hidden = true;
        const url = new URL(base);
        const data = new FormData(form);
        for (const [name, value] of data) {
            if (name === "csrfmiddlewaretoken" || name.startsWith("fit-")) continue;
            const selection = value.trim();
            if (selection && !(name === "sort" && selection === "newest")) url.searchParams.set(name, selection);
        }
        const previous = new URLSearchParams(location.search);
        const submitFit = compare || fitChanged || previous.has("compare") || [...previous.keys()].some(key => key.startsWith("fit-"));
        if (submitFit) {
            data.set("compare", "1");
            clearStaleComparison();
        }
        else if (previous.has("fit")) url.searchParams.set("fit", previous.get("fit"));
        const run = () => load(url, "filter", submitFit ? data : null);
        if (debounce) timer = setTimeout(run, 300);
        else run();
    }

    form.addEventListener("input", event => {
        if (event.target === search && !event.isComposing) filter(true);
    });
    form.addEventListener("change", event => {
        const control = event.target;
        if (control === quick) places.value = quick.checked ? "1" : "";
        else if (!control.matches("select[name]")) return;
        else if (control.name.startsWith("fit-")) {
            fitChanged = true;
            return filter(true, true);
        }
        quick.checked = Boolean(places.value);
        filter();
    });
    form.addEventListener("submit", event => {
        event.preventDefault();
        filter(false, event.submitter?.name === "compare");
    });
    root.addEventListener("error", event => {
        if (event.target.matches?.("[data-team-art]")) event.target.hidden = true;
    }, true);
    root.addEventListener("click", event => {
        if (event.target.closest("[data-load-more]")) return loadMore();
        const link = event.target.closest("a[data-team-nav]");
        if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        cancel();
        next = null;
        load(new URL(link.href), "link");
    });
    retryButton.addEventListener("click", () => retry?.());
    addEventListener("popstate", event => {
        if (denied) return;
        cancel();
        next = null;
        section.hidden = true;
        restoring = event.state?.teams?.scope === navigation.scope ? event.state.teams : null;
        load(new URL(location.href), "restore");
    });
    addEventListener("pagehide", () => {
        navigation.capture();
        cancel();
    });

    window.teammateRoles.setup(form);
    form.querySelector("[data-apply-filters]").hidden = true;
    quick.parentElement.hidden = false;
    quick.checked = Boolean(places.value);
    restoring = navigation.initial;
    finishPage(section);
})();
