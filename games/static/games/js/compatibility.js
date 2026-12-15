(() => {
    const root = document.querySelector("[data-compatibility]");
    if (!root) return;

    const field = name => root.querySelector(`[data-compatibility-${name}]`);
    const state = field("state");
    const message = field("message");
    const retry = field("retry");
    const results = field("results");
    const games = field("games");
    const more = field("more");
    const pageMessage = field("page-message");
    const labels = {
        common_games: "Common Games", genres: "Genres", ratings: "Rating Similarity",
        activity: "Gaming Activity Similarity", themes: "Themes", game_modes: "Game Modes",
    };
    const headers = {"Accept": "application/json", "X-GameHub-Account": root.dataset.account};
    let active;
    let next;
    const seen = new Set();
    const observer = typeof IntersectionObserver === "function" ? new IntersectionObserver(entries => {
        if (next && !active && entries.some(entry => entry.isIntersecting)) void load(next, true);
    }, {rootMargin: "200px"}) : null;

    function element(tag, text, className) {
        const node = document.createElement(tag);
        if (text !== undefined) node.textContent = text;
        if (className) node.className = className;
        return node;
    }

    function percent(value) {
        return Number.isFinite(value) ? `${Math.round(value)}%` : "Unavailable";
    }

    function showState(text, showRetry = false) {
        message.textContent = text;
        state.hidden = !text;
        retry.hidden = !showRetry;
    }

    function clearResults() {
        observer?.disconnect();
        active?.abort();
        active = undefined;
        next = null;
        seen.clear();
        results.hidden = true;
        for (const name of ["stats", "explanations", "breakdown", "interests", "games"]) {
            field(name).replaceChildren();
        }
        field("score").textContent = "—";
        field("ring").style.removeProperty("--score");
        pageMessage.textContent = "";
        more.hidden = true;
        more.disabled = false;
        more.textContent = "Load More";
    }

    function readUrl(value, image = false) {
        if (typeof value !== "string" || !value) return null;
        try {
            const url = new URL(value, window.location.href);
            if (url.origin === window.location.origin || (image && url.protocol === "https:")) return url.href;
        } catch {
            return null;
        }
        return null;
    }

    function addGames(data) {
        for (const game of data.common_games) {
            if (seen.has(game.key)) continue;
            seen.add(game.key);
            const details = readUrl(game.details_url);
            const card = element(details ? "a" : "article", undefined, "compatibility-game");
            if (details) card.href = details;
            const media = element("div", undefined, "compatibility-cover");
            const fallback = element("span", "No image available");
            media.append(fallback);
            const imageUrl = readUrl(game.cover_url, true);
            if (imageUrl) {
                const image = element("img");
                image.alt = "";
                image.loading = "lazy";
                image.referrerPolicy = "no-referrer";
                image.addEventListener("load", () => { fallback.hidden = true; }, {once: true});
                image.addEventListener("error", () => { image.hidden = true; }, {once: true});
                image.src = imageUrl;
                media.append(image);
            }
            card.append(media, element("h3", game.title));
            games.append(card);
        }
        field("empty").hidden = seen.size !== 0;
        next = readUrl(data.pagination.next_url);
        more.hidden = !next || Boolean(observer);
        pageMessage.textContent = !next && seen.size ? "All common games loaded." : "";
        if (observer && next) observer.observe(pageMessage);
    }

    function render(data) {
        const score = data.compatibility_score;
        field("score").textContent = data.sufficient_data ? percent(score) : "—";
        field("ring").style.setProperty("--score", Number.isFinite(score) ? `${score}%` : "0%");
        field("insufficient").hidden = data.sufficient_data;
        const componentScores = Object.fromEntries(data.components.map(item => [item.kind, item.score]));
        for (const [label, value] of [
            ["Data Coverage", percent(data.data_coverage)],
            ["Common Games", data.common_games_count],
            ["Shared Genres", data.shared_interests.genres.count],
            ["Rating Similarity", percent(componentScores.ratings)],
            ["Gaming Activity Similarity", percent(componentScores.activity)],
        ]) {
            const item = element("div");
            item.append(element("dt", label), element("dd", value));
            field("stats").append(item);
        }
        for (const text of data.explanations) field("explanations").append(element("li", text));
        for (const {kind, score: similarity, weight} of data.components) {
            const item = element("div", undefined, "compatibility-component");
            item.append(element("h3", labels[kind]), element("p", `${percent(similarity)} · ${weight}% weight`));
            if (Number.isFinite(similarity)) {
                const meter = element("meter");
                meter.max = 100;
                meter.value = similarity;
                meter.setAttribute("aria-label", labels[kind]);
                item.append(meter);
            }
            field("breakdown").append(item);
        }
        for (const [kind, interest] of Object.entries(data.shared_interests)) {
            const item = element("div");
            item.append(element("h3", `Shared ${labels[kind]}`));
            if (interest.names.length) {
                const list = element("ul");
                for (const name of interest.names) list.append(element("li", name));
                item.append(list);
            }
            if (interest.count > interest.names.length) {
                const unnamed = interest.count - interest.names.length;
                item.append(element("p", `${unnamed} shared ${unnamed === 1 ? "interest" : "interests"} without a name.`));
            } else if (!interest.count) {
                item.append(element("p", "No shared interests to display."));
            }
            field("interests").append(item);
        }
        addGames(data);
    }

    async function load(url, append = false) {
        if (active) return;
        const controller = new AbortController();
        active = controller;
        if (append) {
            observer?.disconnect();
            more.disabled = true;
            more.textContent = "Loading…";
            pageMessage.textContent = "Loading more games…";
        } else {
            showState("Loading comparison…");
        }
        try {
            const response = await fetch(url, {
                credentials: "same-origin", cache: "no-store", headers,
                signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
            });
            if (active !== controller) return;
            if ([401, 403, 404].includes(response.status) || response.redirected) {
                clearResults();
                showState("This comparison is unavailable. Check your sign-in and sharing permissions.");
                return;
            }
            if (!response.ok) throw new Error("Comparison unavailable");
            const data = await response.json();
            if (active !== controller) return;
            if (append) addGames(data);
            else {
                render(data);
                results.hidden = false;
                showState("");
            }
        } catch {
            if (active !== controller) return;
            if (append) {
                pageMessage.textContent = "Could not load more games.";
                more.hidden = false;
                more.textContent = "Try again";
            } else {
                clearResults();
                showState("Could not load the comparison.", true);
            }
        } finally {
            if (active === controller) {
                active = undefined;
                more.disabled = false;
                if (more.textContent !== "Try again") more.textContent = "Load More";
            }
        }
    }

    retry.addEventListener("click", () => load(root.dataset.url));
    more.addEventListener("click", () => { if (next) void load(next, true); });
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) clearResults();
        else void load(root.dataset.url);
    });
    window.addEventListener("pagehide", clearResults);
    window.addEventListener("pageshow", event => { if (event.persisted) void load(root.dataset.url); });
    if (!document.hidden) void load(root.dataset.url);
})();
