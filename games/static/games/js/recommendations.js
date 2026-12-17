(() => {
    const section = document.querySelector("[data-recommendations]");
    if (!section) return;

    const title = section.querySelector("h2");
    const description = section.querySelector("[data-recommendation-description]");
    const grid = section.querySelector("[data-recommendation-grid]");
    const state = section.querySelector("[data-recommendation-state]");
    const message = section.querySelector("[data-recommendation-message]");
    const retry = section.querySelector("[data-recommendation-retry]");
    const signIn = section.querySelector("[data-recommendation-sign-in]");
    const feedback = section.querySelector("[data-recommendation-feedback]");
    const template = section.querySelector("[data-recommendation-card]");
    const csrfToken = section.querySelector("[name=csrfmiddlewaretoken]").value;
    const {url, libraryAccount} = section.dataset;
    const revisionHeader = "X-GameHub-Library-Revision";
    const unconfirmedAdds = new WeakSet();
    let loading = false;
    let revision;
    let adding = 0;
    let refreshRequested = false;
    let restored = false;

    function showState(text, action = "") {
        message.textContent = text;
        state.hidden = !text;
        retry.hidden = action !== "retry";
        signIn.hidden = action !== "sign-in";
    }

    async function addGame(game, card, button) {
        if (button.disabled || loading || refreshRequested) return;
        const errorMessage = card.querySelector("[data-card-error]");
        button.disabled = true;
        button.textContent = "Adding…";
        errorMessage.hidden = true;
        adding += 1;

        function finish(message) {
            const focusWasOnButton = document.activeElement === button;
            card.remove();
            feedback.textContent = message;
            feedback.hidden = false;
            if (!grid.children.length) {
                grid.hidden = true;
                showState("No more recommendations to show.");
            }
            if (focusWasOnButton) {
                const nextButton = grid.querySelector("[data-card-add]:enabled");
                (nextButton || section.querySelector('a[href]')).focus({preventScroll: true});
            }
        }

        async function verify() {
            try {
                const statusUrl = new URL(game.game_url, window.location.href);
                if (statusUrl.origin !== window.location.origin) throw new Error("Invalid game URL");
                const response = await fetch(statusUrl, {
                    credentials: "same-origin", cache: "no-store",
                    signal: AbortSignal.timeout(10000), headers: {"Accept": "application/json"},
                });
                if (response.status === 401 || response.redirected) {
                    showState("Sign in again to check your library.", "sign-in");
                    return false;
                }
                if (!response.ok) throw new Error("Library status unavailable");
                const result = await response.json();
                if (result?.saved === true) {
                    unconfirmedAdds.delete(card);
                    finish(`${game.title} is in My Library.`);
                    return false;
                }
                if (result?.saved !== false) throw new Error("Invalid library status");
                unconfirmedAdds.delete(card);
                return true;
            } catch {
                errorMessage.textContent = "Could not verify the result. Try again to check My Library.";
                errorMessage.hidden = false;
                return false;
            }
        }

        try {
            if (unconfirmedAdds.has(card) && !await verify()) return;
            const response = await fetch(game.add_url, {
                method: "POST",
                credentials: "same-origin",
                signal: AbortSignal.timeout(35000),
                headers: {
                    "Accept": "application/json",
                    "X-CSRFToken": csrfToken,
                    "X-Requested-With": "XMLHttpRequest",
                },
                body: game.add_token ? new URLSearchParams({token: game.add_token}) : undefined,
            });
            if (response.status === 401 || response.redirected) {
                showState("Sign in again to add games to your library.", "sign-in");
                return;
            }

            const result = await response.json().catch(() => null);
            if (response.status === 403 && result?.code === "token_expired") {
                showState("This recommendation expired. Refresh your recommendations and try again.", "retry");
                return;
            }
            if (!response.ok && (result || response.status < 500)) {
                errorMessage.textContent = result?.error || "Unable to add the game. Please try again.";
                errorMessage.hidden = false;
                return;
            }
            if (!response.ok || result?.success !== true) throw new Error("Unconfirmed library change");
            finish(result.created ? `${game.title} was added to My Library.` : `${game.title} is already in My Library.`);
        } catch {
            unconfirmedAdds.add(card);
            if (await verify()) {
                errorMessage.textContent = "This game is not in My Library yet. You can try adding it again.";
                errorMessage.hidden = false;
            }
        } finally {
            button.disabled = false;
            button.textContent = "Add to Library";
            adding -= 1;
            if (!adding && refreshRequested) {
                void loadRecommendations(true);
            }
        }
    }

    function gameCard(game, personalized) {
        const card = template.content.firstElementChild.cloneNode(true);
        const link = card.querySelector("[data-card-link]");
        const name = card.querySelector("[data-card-title]");
        // Details are served by GameHub. The Add button remains a separate action.
        name.textContent = game.title;
        if (typeof game.game_url === "string" && game.game_url.startsWith("/")) {
            try {
                const page = new URL(window.location.href);
                const details = new URL(game.game_url, page);
                if (details.origin === page.origin) {
                    link.href = details.href;
                    link.textContent = game.title;
                    link.hidden = false;
                    name.hidden = true;
                }
            } catch {
                // Keep the readable title when the URL is malformed.
            }
        }

        const image = card.querySelector("[data-card-cover]");
        const fallback = card.querySelector("[data-card-placeholder]");
        if (game.cover) {
            try {
                const url = new URL(game.cover, window.location.href);
                if (url.protocol === "https:" || url.protocol === "http:") {
                    image.addEventListener("error", () => {
                        image.hidden = true;
                        fallback.hidden = false;
                    }, {once: true});
                    image.hidden = false;
                    fallback.hidden = true;
                    image.src = url.href;
                }
            } catch {
                // Keep the placeholder for an invalid cover URL.
            }
        }

        const meta = card.querySelector("[data-card-meta]");
        const genres = Array.isArray(game.genres) ? game.genres.join(", ") : "";
        const year = Number.isInteger(game.release_year) && game.release_year > 0 ? game.release_year : "";
        meta.textContent = [genres, year].filter(Boolean).join(" · ");
        meta.hidden = !meta.textContent;

        const match = card.querySelector("[data-card-match]");
        if (personalized && Number.isInteger(game.match_score) && game.match_score >= 0 && game.match_score <= 100) {
            match.textContent = `${game.match_score}% Match`;
            match.hidden = false;
        }
        if (personalized && game.reason) {
            const reason = card.querySelector("[data-card-reason]");
            reason.textContent = game.reason;
            reason.hidden = false;
        }

        const button = card.querySelector("[data-card-add]");
        button.addEventListener("click", () => addGame(game, card, button));
        return card;
    }

    function showCards() {
        grid.hidden = !grid.children.length;
        showState(grid.hidden ? "No eligible games to show right now." : "");
    }

    async function loadRecommendations(revalidate = false) {
        if (revalidate) grid.hidden = true;
        if (adding || loading) {
            if (revalidate) refreshRequested = true;
            return;
        }
        refreshRequested = false;
        loading = true;
        grid.setAttribute("aria-busy", "true");
        showState("Loading recommendations…");

        try {
            const headers = {"Accept": "application/json", "X-GameHub-Account": libraryAccount};
            if (revalidate && revision) headers[revisionHeader] = revision;
            const response = await fetch(url, {
                credentials: "same-origin",
                cache: "no-store",
                signal: AbortSignal.timeout(15000),
                headers,
            });
            if (refreshRequested) return;
            if (response.status === 401 || response.redirected) {
                grid.replaceChildren();
                grid.hidden = true;
                revision = undefined;
                showState("Sign in to see your recommendations.", "sign-in");
                return;
            }
            if (response.status === 204) {
                showCards();
                return;
            }
            if (!response.ok) throw new Error("Unable to load recommendations.");
            const result = await response.json();
            if (refreshRequested) return;
            const personalized = result.mode === "personalized";
            if ((!personalized && result.mode !== "general") || !Array.isArray(result.items)) {
                throw new Error("Invalid recommendations response.");
            }

            title.textContent = personalized ? "Recommended for You" : "Catalog Suggestions";
            description.textContent = personalized ? "Based on your gaming activity. Match estimates how closely a game fits your preferences."
                : "General picks from the GameHub catalog.";
            description.hidden = false;
            grid.replaceChildren(...result.items.map(game => gameCard(game, personalized)));
            revision = response.headers.get(revisionHeader);
            showCards();
        } catch {
            showState("Unable to load games. Please try again.", "retry");
        } finally {
            loading = false;
            grid.setAttribute("aria-busy", "false");
            if (refreshRequested) void loadRecommendations(true);
        }
    }

    retry.addEventListener("click", () => loadRecommendations());
    window.addEventListener("pagehide", () => { restored = false; });
    window.addEventListener("pageshow", event => {
        if (event.persisted && !restored) {
            restored = true;
            void loadRecommendations(true);
        }
    });
    void loadRecommendations();
})();
