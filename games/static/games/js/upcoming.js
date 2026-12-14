(() => {
    const section = document.querySelector("[data-upcoming]");
    if (!section) return;

    const find = name => section.querySelector('[data-upcoming-' + name + ']');
    const preview = section.dataset.mode === "preview";
    const announced = section.dataset.mode === "announced";
    const grid = find("grid");
    const template = find("card");
    const form = find("form");
    const sentinel = find("sentinel");
    const more = find("more");
    const defaults = announced ? {q: "", genre: "", platform: "", sort: "title_asc"}
        : {q: "", genre: "", platform: "", period: "next_12_months", sort: "date_asc"};
    const fields = Object.keys(defaults);
    const monthPattern = /^([0-9]{4})-(0[1-9]|1[0-2])$/;
    const customPeriod = "custom";
    const customFields = find("custom-period");
    const coverage = find("coverage");
    const libraryLabels = new Map([
        ["plan_to_play", "Plan to Play"], ["playing", "Playing"],
        ["completed", "Completed"], ["dropped", "Dropped"],
    ]);
    const releaseLabels = new Map([
        ["port", "New Platform"], ["full_release_after_early_access", "Full Release after Early Access"],
    ]);
    const shown = new Set();
    let filters = {...defaults};
    let monthsByYear = groupMonths(form ? JSON.parse(section.querySelector("#upcoming-month-options").textContent) : []);
    let catalogVersion = null;
    let pending = null;
    let next = null;
    let retryNext = false;
    let retryAt = 0;
    let retryTimer;
    let timer;

    const observer = sentinel && typeof IntersectionObserver === "function"
        ? new IntersectionObserver(entries => {
            if (entries.some(entry => entry.isIntersecting) && next && !retryNext && !awaitingMonth()) loadPage(next);
        }, {rootMargin: "300px"})
        : null;

    function safeURL(value) {
        if (typeof value !== "string" || !value.trim()) return null;
        try {
            const url = new URL(value, window.location.href);
            return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url : null;
        } catch {
            return null;
        }
    }

    function localURL(value) {
        const url = safeURL(value);
        return url?.origin === window.location.origin ? url : null;
    }

    function linkURL(action) {
        if (action?.method !== "GET") return null;
        if (action.kind === "igdb") {
            const url = safeURL(action.url);
            return url?.origin === "https://www.igdb.com" && /^\/games\/[a-z0-9]+(?:-+[a-z0-9]+)*$/.test(url.pathname)
                && !url.search && !url.hash ? url : null;
        }
        return localURL(action.url);
    }

    function steamStoreURL(value) {
        const url = safeURL(value);
        return url?.origin === "https://store.steampowered.com" && /^\/app\/[1-9][0-9]*\/$/.test(url.pathname)
            && !url.search && !url.hash ? url : null;
    }

    function renderLink(link, url) {
        if (url) link.href = url.href;
        else link.removeAttribute("href");
        link.hidden = !url;
    }

    function showText(node, value) {
        node.textContent = typeof value === "string" ? value : "";
        node.hidden = !node.textContent;
    }

    function setFilterParams(params, selection) {
        params.delete("month");
        if (announced) {
            params.set("mode", "announced");
            params.delete("period");
        }
        for (const name of fields) {
            params.delete(name);
            const value = selection[name];
            if (value && value !== defaults[name]) {
                params.set(name === "period" && monthPattern.test(value) ? "month" : name, value);
            }
        }
    }

    function updateFilterURL() {
        const url = new URL(window.location.href);
        setFilterParams(url.searchParams, filters);
        window.history.replaceState(window.history.state, "", url);
    }

    function dataURL(selection, cursor, {version, igdbId} = {}) {
        const url = new URL(section.dataset.url, window.location.href);
        if (preview) url.searchParams.set("mode", "preview");
        else setFilterParams(url.searchParams, selection);
        if (cursor) url.searchParams.set("page", cursor.page);
        if (version) url.searchParams.set("version", version);
        if (igdbId != null) url.searchParams.set("igdb_id", igdbId);
        return url;
    }

    async function postAction(action) {
        const url = action?.method === "POST" && localURL(action.url);
        const csrf = section.querySelector("[name=csrfmiddlewaretoken]")?.value;
        if (!url || !csrf) throw new Error("Action unavailable");
        const body = new URLSearchParams();
        if (action.token) body.set("token", action.token);
        const response = await fetch(url, {
            method: "POST",
            credentials: "same-origin",
            redirect: "manual",
            signal: AbortSignal.timeout(35000),
            headers: {"Accept": "application/json", "X-CSRFToken": csrf, "X-Requested-With": "XMLHttpRequest"},
            body,
        });
        if (response.status === 401 || response.redirected || response.type === "opaqueredirect") {
            return {signedOut: true};
        }
        const data = await response.json().catch(() => null);
        return {data, ok: response.ok, status: response.status, expired: response.status === 403 && data?.code === "token_expired"};
    }

    function makeCard(game, selection) {
        const card = template.content.firstElementChild.cloneNode(true);
        const field = name => card.querySelector('[data-card-' + name + ']');
        const image = field("image");
        const placeholder = field("placeholder");
        const cover = safeURL(game.cover_url);
        const fallback = cover && [
            window.location.origin, "https://images.igdb.com", "https://shared.fastly.steamstatic.com",
        ].includes(cover.origin) ? cover : null;
        const background = safeURL(game.background_url);
        const landscape = background?.origin === "https://images.igdb.com" ? background : null;

        if (landscape || fallback) {
            image.dataset.layout = landscape ? "landscape" : "cover";
            image.addEventListener("load", () => {
                if (image.naturalWidth / image.naturalHeight < 1.25) image.dataset.layout = "cover";
            });
            image.addEventListener("error", () => {
                if (image.dataset.layout === "landscape" && fallback) {
                    image.dataset.layout = "cover";
                    image.src = fallback.href;
                    return;
                }
                image.hidden = true;
                placeholder.hidden = false;
            });
            image.hidden = false;
            placeholder.hidden = true;
            image.src = (landscape || fallback).href;
        }

        const release = game.release;
        field("title").textContent = game.title;
        field("title").title = game.title;
        field("date").textContent = release.display_date;
        const days = release.countdown_days;
        showText(field("countdown"), release.precision === "YYYYMMDD" && Number.isInteger(days) && days > 0
            ? days + (days === 1 ? " day left" : " days left") : "");
        showText(field("kind"), releaseLabels.get(release.kind));
        const genreNames = Array.isArray(game.genres) ? game.genres : [];
        showText(field("genres"), genreNames.filter(name => typeof name === "string" && name.trim()).join(" · "));
        const platforms = field("platforms");
        for (const platform of Array.isArray(game.platforms) ? game.platforms : []) {
            if (typeof platform?.name !== "string" || !platform.name.trim()) continue;
            const item = document.createElement("li");
            item.textContent = platform.name;
            platforms.append(item);
        }
        platforms.hidden = !platforms.children.length;
        showText(field("date-scope"), !announced && platforms.children.length > 1 ? release.platform_name : "");
        renderLink(field("steam-link"), steamStoreURL(game.steam_store_url));

        const detailsButton = field("details-button");
        const libraryButton = field("library-button");
        let working = "";
        let signedOut = false;
        let needsVerification = false;

        function renderActions() {
            const label = libraryLabels.get(game.library_status);
            renderLink(field("details-link"), linkURL(game.details_action));
            renderLink(field("library-link"), linkURL(game.library_action));
            detailsButton.hidden = signedOut || game.details_action?.method !== "POST" || !localURL(game.details_action.url);
            libraryButton.hidden = signedOut || !!label || game.library_action?.method !== "POST" || !localURL(game.library_action.url);
            detailsButton.disabled = libraryButton.disabled = !!working;
            detailsButton.textContent = working === "details" ? "Opening…" : "View Details";
            libraryButton.textContent = working === "library" ? "Adding…" : (announced ? "Plan to Play" : "Add to My Library");
            showText(field("library-status"), label);
        }

        function feedback(message, signIn = false) {
            field("feedback").hidden = !message;
            field("message").textContent = message;
            const login = signIn ? localURL(section.dataset.loginUrl) : null;
            if (login) login.searchParams.set("next", window.location.pathname + window.location.search);
            renderLink(field("sign-in"), login);
        }

        function sessionExpired() {
            signedOut = true;
            feedback("Your session expired.", true);
        }

        async function renewLibraryAction() {
            const response = await fetch(dataURL(selection, null, {igdbId: game.igdb_id}), {
                credentials: "same-origin", headers: {"Accept": "application/json"},
                signal: AbortSignal.timeout(10000),
            });
            if (response.status === 401 || response.redirected) {
                sessionExpired();
                return false;
            }
            if (!response.ok) throw new Error("Unable to refresh the action");
            const result = await response.json();
            const fresh = result.items?.find(item => item.igdb_id === game.igdb_id);
            if (!fresh) {
                feedback("This game is no longer in the upcoming list.");
                return false;
            }
            if (fresh.library_action?.kind === "sign_in") {
                sessionExpired();
                return false;
            }
            game = {...game, library_action: fresh.library_action, library_status: fresh.library_status,
                details_action: fresh.details_action};
            if (libraryLabels.has(game.library_status)) {
                feedback("Already in My Library.");
                return false;
            }
            return true;
        }

        async function verifyLibraryAdd() {
            try {
                const canAdd = await renewLibraryAction();
                needsVerification = !canAdd && !libraryLabels.has(game.library_status);
                return canAdd;
            } catch {
                feedback("Could not verify the result. Try again to check My Library.");
                return false;
            }
        }

        async function runAction(kind) {
            if (working || signedOut) return;
            if (kind === "library" && libraryLabels.has(game.library_status)) return;
            working = kind;
            feedback("");
            renderActions();
            try {
                if (kind === "library" && needsVerification && !await verifyLibraryAdd()) return;
                let result = await postAction(kind === "details" ? game.details_action : game.library_action);
                if (kind === "library" && result.expired && game.library_action?.kind === "external") {
                    if (!await renewLibraryAction()) return;
                    result = await postAction(game.library_action);
                }
                if (result.signedOut) {
                    sessionExpired();
                    return;
                }
                if (!result.ok && (result.data || result.status < 500)) {
                    feedback(kind === "details" ? "Could not open the game. Please try again."
                        : "Could not add the game. Please try again.");
                    return;
                }
                if (!result.ok || result.data?.success !== true) throw new Error("Unconfirmed action");
                if (kind === "details") {
                    const destination = localURL(result.data.url);
                    if (!destination) throw new Error("Invalid details link");
                    window.location.assign(destination.href);
                    return;
                }

                if (!libraryLabels.has(result.data.library_status)) throw new Error("Missing library status");
                game.library_status = result.data.library_status;
                const destination = localURL(result.data.details_url);
                if (destination) game.details_action = {kind: "local", method: "GET", url: destination.href};
                feedback(result.data.created ? "Added to My Library." : "Already in My Library.");
            } catch {
                if (kind === "details") {
                    feedback("Could not open the game. Please try again.");
                } else {
                    needsVerification = true;
                    if (await verifyLibraryAdd()) {
                        feedback("This game is not in My Library yet. You can try adding it again.");
                    }
                }
            } finally {
                working = "";
                renderActions();
            }
        }

        detailsButton.addEventListener("click", () => runAction("details"));
        libraryButton.addEventListener("click", () => runAction("library"));
        renderActions();
        return card;
    }

    function state(message = "", retry = false) {
        clearTimeout(retryTimer);
        find("state").hidden = !message;
        find("message").textContent = message;
        find("retry").hidden = !retry;
        if (retry) updateRetry();
    }

    function updateRetry() {
        const button = find("retry");
        const remaining = Math.max(0, Math.ceil((retryAt - Date.now()) / 1000));
        button.disabled = remaining > 0;
        button.textContent = remaining ? `Try again in ${remaining}s` : "Try Again";
        if (remaining) retryTimer = setTimeout(updateRetry, 1000);
    }

    function rememberRetry(response) {
        if (response.status !== 503 && response.status !== 429) return;
        const header = response.headers?.get("Retry-After");
        if (!header) return;
        const now = Date.now();
        const until = /^\d+$/.test(header) ? now + Number(header) * 1000 : Date.parse(header);
        if (Number.isFinite(until) && until > now) retryAt = until;
    }

    function option(value, label) {
        const element = document.createElement("option");
        element.value = String(value);
        element.textContent = label;
        return element;
    }

    function choose(name, value) {
        const select = form.elements[name];
        if (value && !Array.from(select.options).some(item => item.value === value)) {
            select.append(option(value, name === "platform" ? "Selected platform" : value));
        }
        select.value = value;
    }

    function groupMonths(items) {
        const groups = new Map();
        for (const {value, label} of items) {
            const match = monthPattern.exec(value);
            if (!match || typeof label !== "string") continue;
            const [, year, month] = match;
            if (!groups.has(year)) groups.set(year, new Map());
            groups.get(year).set(month, label.replace(/ [0-9]{4}$/, ""));
        }
        return groups;
    }

    function isSupportedMonth(value) {
        const match = monthPattern.exec(value);
        return Boolean(match && monthsByYear.get(match[1])?.has(match[2]));
    }

    function selectedPeriod() {
        const {period, month, year} = form.elements;
        if (period.value !== customPeriod) return presetPeriod(period.value);
        const value = year.value + "-" + month.value;
        return isSupportedMonth(value) ? value : "";
    }

    function presetPeriod(value) {
        return value !== customPeriod && Array.from(form.elements.period.options).some(item => item.value === value)
            ? value : defaults.period;
    }

    function awaitingMonth() {
        return !!form && !announced && !selectedPeriod();
    }

    function showMonthHint() {
        showText(find("period-hint"), awaitingMonth() ? "Choose a month to apply your filters." : "");
    }

    function showCustomPeriod(selectedYear = form.elements.year.value, selectedMonth = form.elements.month.value) {
        const {period, month, year} = form.elements;
        const active = period.value === customPeriod;
        customFields.hidden = customFields.disabled = !active;
        if (active) {
            const years = [...monthsByYear.keys()];
            year.replaceChildren(...years.map(value => option(value, value)));
            year.value = monthsByYear.has(selectedYear) ? selectedYear : (years[0] || "");
            const months = monthsByYear.get(year.value) || new Map();
            month.replaceChildren(option("", "Select month"), ...Array.from(months, ([value, label]) => option(value, label)));
            month.value = selectedYear === year.value && months.has(selectedMonth) ? selectedMonth : "";
        } else {
            month.value = year.value = "";
        }
        showMonthHint();
    }

    function restorePeriod(value) {
        const match = monthPattern.exec(value);
        form.elements.period.value = match ? customPeriod : presetPeriod(value);
        showCustomPeriod(match?.[1] || "", match?.[2] || "");
    }

    function showFilters(available) {
        if (!form || !available) return;
        const choices = {
            genre: [["", "All genres"], ...(available.genres || []).map(name => [name, name])],
            platform: [["", "All platforms"], ...(available.platforms || []).map(item => [item.id, item.name])],
            sort: (available.sorts || []).map(item => [item.value, item.label]),
        };
        for (const [name, values] of Object.entries(choices)) {
            if (!values.length) continue;
            const value = form.elements[name].value;
            form.elements[name].replaceChildren(...values.map(([id, label]) => option(id, label)));
            choose(name, value);
        }
        if (!announced && Array.isArray(available.months)) {
            monthsByYear = groupMonths(available.months);
            showCustomPeriod();
        }
    }

    function syncMore() {
        observer?.disconnect();
        const complete = !awaitingMonth();
        const canLoad = next && !pending && !retryNext && complete;
        if (more) {
            more.hidden = !next || retryNext || !!observer || !complete;
            find("load-more").disabled = !!pending;
        }
        if (canLoad) observer?.observe(sentinel);
    }

    async function loadPage(cursor = null) {
        if (pending || awaitingMonth()) return;
        if (retryAt > Date.now()) {
            retryNext = !!cursor;
            state("Upcoming games are temporarily unavailable.", true);
            grid.setAttribute("aria-busy", "false");
            syncMore();
            return;
        }
        const controller = new AbortController();
        const selection = filters;
        pending = controller;
        retryNext = false;
        syncMore();
        grid.setAttribute("aria-busy", "true");
        state(cursor ? "Loading more games…" : (announced ? "Loading announced games…" : "Loading upcoming games…"));
        try {
            const version = cursor?.version || catalogVersion;
            const response = await fetch(dataURL(selection, cursor, {version}), {
                signal: AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]),
                credentials: "same-origin", headers: {"Accept": "application/json"},
            });
            const result = await response.json().catch(() => null);
            if (pending !== controller) return;
            rememberRetry(response);
            if (response.ok && result?.status === "offline_demo") {
                next = catalogVersion = null;
                state("Live release information is unavailable in the offline demo.");
                return;
            }
            if (version && response.status === 409 && result?.restart === true) {
                catalogVersion = null;
                return resetResults();
            }
            if (!response.ok || !Array.isArray(result?.items) || !Number.isInteger(result.total) || result.total < 0) {
                throw new Error("Invalid catalog response");
            }
            if (version && result.catalog_version !== version) {
                catalogVersion = null;
                return resetResults();
            }

            let following = null;
            if (!preview && result.pagination?.has_more) {
                const page = result.pagination.next_page;
                if (!Number.isInteger(page) || page <= (cursor?.page || 1) || !result.catalog_version) {
                    throw new Error("Invalid next page");
                }
                following = {page, version: result.catalog_version};
            }

            catalogVersion = result.catalog_version || null;
            if (!cursor) {
                showFilters(result.available_filters);
                if (form && monthPattern.test(selection.period) && !isSupportedMonth(selection.period)) {
                    filters = {...selection, period: defaults.period};
                    restorePeriod(filters.period);
                    updateFilterURL();
                    return resetResults();
                }
            }

            const cards = [];
            const addedIds = new Set();
            let validItems = 0;
            for (const game of result.items) {
                if (!game || !Number.isInteger(game.igdb_id) || game.igdb_id < 1
                    || typeof game.title !== "string" || !game.title.trim()
                    || (game.release?.precision === "TBD") !== announced
                    || typeof game.release?.display_date !== "string" || !game.release.display_date.trim()) continue;
                validItems += 1;
                if (shown.has(game.igdb_id) || addedIds.has(game.igdb_id)) continue;
                cards.push(makeCard(game, selection));
                addedIds.add(game.igdb_id);
            }
            if (result.items.length && !validItems) throw new Error("Invalid catalog cards");
            grid.append(...cards);
            for (const id of addedIds) shown.add(id);
            next = following;
            if (form) showText(find("count"), result.total + (result.total === 1 ? " result" : " results"));
            const notes = [];
            if (validItems !== result.items.length) notes.push("Some releases could not be displayed.");
            if (result.cache?.freshness === "stale") {
                notes.push("Showing the last available release data.");
            }
            if (coverage) showText(coverage, result.limited ? "Release listings may be incomplete." : "");
            else if (result.limited) notes.push("Some upcoming releases may be missing.");
            if (form && selection.sort === "most_anticipated" && result.total) {
                const source = section.dataset.simulatedInterest === "true"
                    ? "Using simulated wishlist interest for this demo."
                    : "Using Steam wishlist interest via IGDB where available.";
                notes.push(result.has_interest ? source
                    : "Interest data is unavailable for these games. Showing release date order.");
            }
            showText(find("notice"), notes.join(" "));
            const empty = announced ? "No announced games match your filters." : "No upcoming games match your filters.";
            state(shown.size ? "" : (preview ? "No upcoming games are available right now." : empty));
        } catch {
            if (pending !== controller) return;
            retryNext = !!cursor;
            const error = announced ? "Could not load announced games." : "Could not load upcoming games.";
            state(cursor ? "Could not load more releases." : error, true);
        } finally {
            if (pending === controller) {
                pending = null;
                grid.setAttribute("aria-busy", "false");
                syncMore();
            }
        }
    }

    function resetResults(debounce = false) {
        clearTimeout(timer);
        timer = undefined;
        pending?.abort();
        pending = next = null;
        retryNext = false;
        shown.clear();
        grid.replaceChildren();
        if (form) showText(find("count"), "");
        showText(find("notice"), "");
        if (coverage) showText(coverage, "");
        syncMore();
        if (debounce) {
            grid.setAttribute("aria-busy", "true");
            state(announced ? "Loading announced games…" : "Loading upcoming games…");
            timer = setTimeout(() => {
                timer = undefined;
                loadPage();
            }, 250);
        } else {
            return loadPage();
        }
    }

    function restoreFilters() {
        const params = new URLSearchParams(window.location.search);
        filters = {...defaults};
        for (const name of fields) filters[name] = params.get(name) || defaults[name];
        form.elements.q.value = filters.q;
        for (const name of ["genre", "platform", "sort"]) choose(name, filters[name]);
        if (announced) {
            if (params.has("period") || params.has("month")) updateFilterURL();
            return resetResults();
        }
        const month = params.get("month");
        filters.period = isSupportedMonth(month) ? month : presetPeriod(params.get("period"));
        restorePeriod(filters.period);
        if ((params.has("month") && !isSupportedMonth(month)) ||
            (params.has("period") && filters.period !== params.get("period"))) updateFilterURL();
        return resetResults();
    }

    function applyFilters(debounce = false) {
        const selection = Object.fromEntries(fields.map(name => [name, form.elements[name].value.trim() || defaults[name]]));
        if (!announced) selection.period = selectedPeriod();
        if ((!announced && !selection.period) || fields.every(name => selection[name] === filters[name])) return syncMore();
        filters = selection;
        updateFilterURL();
        return resetResults(debounce);
    }

    find("retry").addEventListener("click", () => loadPage(retryNext ? next : null));
    if (form) {
        find("load-more").addEventListener("click", () => { if (next && !awaitingMonth()) return loadPage(next); });
        form.elements.q.addEventListener("input", () => applyFilters(true));
        form.addEventListener("change", event => {
            const {name} = event.target;
            if (name === "q") return;
            if (name === "period" || name === "year") showCustomPeriod();
            if (name === "month") showMonthHint();
            return applyFilters();
        });
        form.addEventListener("submit", event => {
            event.preventDefault();
            if (awaitingMonth()) return;
            if (timer != null) {
                clearTimeout(timer);
                timer = undefined;
                if (!pending) return loadPage();
            }
            return applyFilters();
        });
        find("clear").addEventListener("click", () => {
            form.elements.q.value = "";
            for (const name of ["genre", "platform", "sort"]) choose(name, defaults[name]);
            if (!announced) restorePeriod(defaults.period);
            return applyFilters();
        });
        window.addEventListener("popstate", restoreFilters);
        restoreFilters();
    } else {
        loadPage();
    }
})();
