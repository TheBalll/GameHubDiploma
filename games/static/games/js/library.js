
document.addEventListener("DOMContentLoaded", () => {

    const app = document.getElementById("libraryApp");
    if (!app) return;

    const grid = document.getElementById("libraryGrid");
    const scrollSentinel = document.getElementById("libraryScrollSentinel");
    const noResults = document.getElementById("libraryNoResults");
    const loadingState = document.getElementById("libraryLoading");
    const errorState = document.getElementById("libraryError");
    const errorMessage = document.getElementById("libraryErrorMessage");
    const retry = document.getElementById("libraryRetry");

    const totalCount = document.getElementById("totalGames");
    const playingCount = document.getElementById("playingGames");
    const completedCount = document.getElementById("completedGames");
    const steamCount = document.getElementById("steamGames");
    const playtimeCount = document.getElementById("totalPlaytime");
    const plannedCount = document.getElementById("plannedGames");
    const mostPlayedList = document.getElementById("libraryMostPlayed");
    const mostPlayedEmpty = document.getElementById("libraryMostPlayedEmpty");
    const recentlyAddedList = document.getElementById("libraryRecentlyAdded");
    const recentlyAddedEmpty = document.getElementById("libraryRecentlyAddedEmpty");

    const filterButtons = document.querySelectorAll(".library-filter");
    const searchInput = document.getElementById("librarySearch");
    const genreSelect = document.getElementById("libraryGenre");
    const sortSelect = document.getElementById("librarySort");
    const sourceSelect = document.getElementById("librarySource");
    const clearFilters = document.getElementById("libraryClearFilters");
    const resultCount = document.getElementById("libraryResultCount");

    const editModal = document.getElementById("libraryEditModal");
    const editTitle = document.getElementById("libraryEditGameTitle");
    const statusSelect = document.getElementById("libraryStatusSelect");
    const editSave = document.getElementById("libraryEditSave");
    const editCancel = document.getElementById("libraryEditCancel");
    const editError = document.getElementById("libraryEditError");

    const removeModal = document.getElementById("libraryRemoveModal");
    const removeDescription = document.getElementById("libraryRemoveDescription");
    const removeConfirm = document.getElementById("libraryRemoveConfirm");
    const removeCancel = document.getElementById("libraryRemoveCancel");
    const removeError = document.getElementById("libraryRemoveError");

    const csrfToken = document.querySelector(
        "#libraryCsrfForm input[name='csrfmiddlewaretoken']"
    ).value;

    let games = [];
    let matchingGames = [];
    let renderedCount = 0;
    let statusChoices = [];
    let activeFilter = "all";
    let libraryLoaded = false;
    let libraryRequest = 0;
    let writeNeedsVerification = false;
    let selectedGame = null;
    let busy = false;

    const batchSize = 24;
    const observer = new IntersectionObserver(entries => {
        if (entries.at(-1)?.isIntersecting) appendGames();
    }, { rootMargin: "0px 0px 200px 0px" });

    const titleOrder = new Intl.Collator("en", { numeric: true, sensitivity: "base" });
    const hoursFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });
    const dateFormat = new Intl.DateTimeFormat("en", { dateStyle: "medium" });
    const datedEntryFormat = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?(?:Z|[+-]\d{2}:\d{2})$/;


    // CREATE HTML ELEMENT
    function element(tag, className, text) {
        const node = document.createElement(tag);

        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;

        return node;
    }


    function updateStats() {
        const steamGames = games.filter(game => game.is_on_steam);
        const knownTimes = steamGames
            .map(game => game.playtime_minutes)
            .filter(Number.isFinite);
        const totalMinutes = knownTimes.reduce((total, minutes) => total + minutes, 0);

        totalCount.textContent = games.length;
        const stats = totalCount.closest?.(".library-stats");
        if (stats) stats.hidden = games.length === 0;
        steamCount.textContent = steamGames.length;
        playingCount.textContent = games.filter(game => game.status === "playing").length;
        completedCount.textContent = games.filter(game => game.status === "completed").length;
        plannedCount.textContent = games.filter(game => game.status === "plan_to_play").length;
        const unavailable = steamGames.length > 0 && knownTimes.length === 0;
        playtimeCount.dataset.unavailable = String(unavailable);
        playtimeCount.textContent = unavailable
            ? "Unavailable"
            : `${hoursFormat.format(totalMinutes / 60)}h`;
    }

    function sortGames(items, sort) {
        if (sort !== "most_played" && sort !== "least_played") {
            const direction = sort === "title_desc" ? -1 : 1;
            return items.sort((first, second) => direction * titleOrder.compare(first.title, second.title));
        }

        const direction = sort === "most_played" ? -1 : 1;
        return items.sort((first, second) => {
            const firstKnown = Number.isFinite(first.playtime_minutes);
            const secondKnown = Number.isFinite(second.playtime_minutes);
            if (firstKnown !== secondKnown) {
                return firstKnown ? -1 : 1;
            }
            if (firstKnown && first.playtime_minutes !== second.playtime_minutes) {
                return direction * (first.playtime_minutes - second.playtime_minutes);
            }
            return titleOrder.compare(first.title, second.title);
        });
    }

    function updateGenreOptions() {
        const selectedGenre = genreSelect.value;
        const genres = new Map();
        for (const game of games) {
            for (const genre of game.genres) {
                const key = genre.toLowerCase();
                if (!genres.has(key)) genres.set(key, genre);
            }
        }

        // Keep the active genre if a library action removed its last game.
        if (selectedGenre && !genres.has(selectedGenre)) {
            genres.set(selectedGenre, genreSelect.selectedOptions[0].textContent);
        }

        const allGenres = element("option", "", "All Genres");
        allGenres.value = "";
        const options = [...genres.values()].sort(titleOrder.compare).map(genre => {
            const option = element("option", "", genre);
            option.value = genre.toLowerCase();
            return option;
        });
        genreSelect.replaceChildren(allGenres, ...options);
        genreSelect.value = selectedGenre;
    }

    function createCover(game, className) {
        const cover = element("span", className);
        const placeholder = element("span", "library-image-placeholder", "G");
        placeholder.setAttribute("aria-hidden", "true");
        cover.appendChild(placeholder);

        if (game.image) {
            const image = document.createElement("img");
            image.alt = "";
            image.loading = "lazy";
            image.decoding = "async";
            image.addEventListener("error", () => image.remove(), { once: true });
            image.src = game.image;
            cover.appendChild(image);
        }

        return cover;
    }

    function renderHighlightList(list, empty, items, description, ranked = false) {
        const entries = items.map((game, index) => {
            const entry = element("li", "library-highlight-item");
            if (ranked) {
                const rank = element("span", "library-highlight-rank", index + 1);
                rank.setAttribute("aria-hidden", "true");
                entry.appendChild(rank);
            }

            const url = game.details_url || game.steam_url;
            const gameInfo = element(url ? "a" : "span", "library-highlight-game");
            if (url) gameInfo.href = url;
            const title = element("span", "library-highlight-name", game.title);
            title.title = game.title;
            gameInfo.append(createCover(game, "library-highlight-cover"), title);
            entry.append(gameInfo, element("span", "library-highlight-meta", description(game)));
            return entry;
        });
        list.replaceChildren(...entries);
        empty.hidden = entries.length > 0;
    }

    function updateHighlights() {
        const played = games.filter(game => game.is_on_steam && game.playtime_minutes > 0);
        const mostPlayed = sortGames(played, "most_played").slice(0, 3);
        renderHighlightList(mostPlayedList, mostPlayedEmpty, mostPlayed, game => game.playtime_display, true);

        const recentlyAdded = games
            .filter(game => Number.isFinite(game.addedAtTimestamp))
            .sort((first, second) =>
                second.addedAtTimestamp - first.addedAtTimestamp ||
                titleOrder.compare(first.title, second.title) || first.id - second.id
            )
            .slice(0, 3);
        renderHighlightList(
            recentlyAddedList,
            recentlyAddedEmpty,
            recentlyAdded,
            game => dateFormat.format(game.addedAtTimestamp)
        );
    }


    function createCard(game) {
        const card = element("article", "library-card");
        card.dataset.status = game.status || "not_added";

        const artwork = element("div", "library-card-artwork");
        const cover = createCover(game, "library-card-image");
        artwork.appendChild(cover);
        if (game.product_type_label) {
            cover.appendChild(element("span", "library-product-type", game.product_type_label));
        }

        const content = element("div", "library-card-info");
        const title = element("h2", "library-card-title", game.title);
        title.title = game.title;
        const genre = element("span", "library-card-genre", game.genre || "Game");
        genre.title = genre.textContent;
        const status = element("span", "library-status", game.status_display || "Not Added");
        status.title = "GameHub Status";

        const playtime = element("div", "library-playtime");
        playtime.append(
            element("span", "", "Steam Playtime"),
            element("strong", "library-playtime-value", game.playtime_display || "Not connected")
        );
        content.append(title, genre, status, playtime);
        card.append(artwork, content);

        const actions = [];
        if (game.is_on_steam && !game.status && game.add_to_library_url) {
            const button = element("button", "", "+ Add to GameHub");
            button.type = "button";
            button.addEventListener("click", () => addSteamGameToLibrary(game, button));
            actions.push(button);
        }
        if (game.details_url) {
            const link = element("a", "", "View Details");
            link.href = game.details_url;
            actions.push(link);
        }
        if (game.community_url) {
            const link = element("a", "", "Game Community");
            link.href = game.community_url;
            actions.push(link);
        }
        if (game.edit_url) {
            const button = element("button", "", "Edit Status");
            button.type = "button";
            button.addEventListener("click", () => openEditModal(game));
            actions.push(button);
        }
        if (game.steam_url) {
            const link = element("a", "", "View on Steam");
            link.href = game.steam_url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            actions.push(link);
        }
        if (game.remove_url) {
            const button = element("button", "library-danger-action", "Remove from Library");
            button.type = "button";
            button.addEventListener("click", () => openRemoveModal(game));
            actions.push(button);
        }

        if (actions.length === 0) return card;

        const footer = element("div", "library-card-footer");
        const primaryAction = actions.shift();
        primaryAction.classList.add("library-primary-action");
        footer.appendChild(primaryAction);

        if (actions.length > 0) {
            const menu = element("details", "library-action-menu");
            const trigger = element("summary", "library-menu-trigger", "⋯");
            trigger.setAttribute("aria-label", "More actions for " + game.title);

            const dropdown = element("div", "library-menu-dropdown");
            for (const action of actions) {
                action.classList.add("library-menu-item");
                action.addEventListener("click", () => { menu.open = false; });
                dropdown.appendChild(action);
            }

            menu.addEventListener("keydown", event => {
                if (event.key === "Escape" && menu.open) {
                    menu.open = false;
                    trigger.focus({ preventScroll: true });
                }
            });

            menu.append(trigger, dropdown);
            footer.appendChild(menu);
        }

        card.appendChild(footer);
        return card;
    }

    function observeRemainingGames() {
        observer.disconnect();
        observer.takeRecords();
        if (renderedCount < matchingGames.length) {
            observer.observe(scrollSentinel);
        }
    }

    function appendGames(limit = batchSize) {
        const nextGames = matchingGames.slice(renderedCount, renderedCount + limit);
        grid.append(...nextGames.map(createCard));
        renderedCount += nextGames.length;

        // Reobserve so a sentinel that stays in view can trigger the next batch.
        observeRemainingGames();
    }

    function renderGames(preserveView = false) {
        if (!libraryLoaded) return;

        const limit = preserveView ? Math.max(batchSize, renderedCount) : batchSize;
        const scrollPosition = preserveView
            ? { left: window.scrollX, top: window.scrollY, behavior: "instant" }
            : null;
        const query = searchInput.value.trim().toLowerCase();
        const genre = genreSelect.value;
        const source = sourceSelect?.value || "all";
        matchingGames = games.filter(game => (
            (game.title.toLowerCase().includes(query) || (game.steam_name || "").toLowerCase().includes(query))
            && (source !== "steam" || game.is_on_steam)
            && (source !== "gamehub" || game.status)
            && (activeFilter === "all" || (game.status || "not_added") === activeFilter)
            && (!genre || game.genres.some(name => name.toLowerCase() === genre))
        ));
        sortGames(matchingGames, sortSelect.value);

        const count = matchingGames.length;
        resultCount.textContent = `${count} ${count === 1 ? "game" : "games"} found`;
        clearFilters.disabled = !(searchInput.value || genre || source !== "all" || activeFilter !== "all");
        noResults.hidden = games.length === 0 || count > 0;

        renderedCount = 0;
        grid.replaceChildren();
        if (games.length === 0) {

            const empty = element("div", "library-feedback");
            const explore = element("a", "library-button", "Explore Games");
            empty.append(
                element("h2", "", "Your library is empty"),
                element("p", "", "Add games from the catalog to start your collection.")
            );

            explore.href = app.dataset.gamesUrl;
            empty.appendChild(explore);

            grid.appendChild(empty);
        }

        appendGames(limit);
        if (scrollPosition) window.scrollTo(scrollPosition);
    }


    // LOAD DATA FROM DJANGO
    function signInAgain() {
        const next = window.location.pathname + window.location.search;
        const params = new URLSearchParams({next});
        window.location.assign(app.dataset.loginUrl + "?" + params.toString());
    }

    async function loadLibrary(preserveView = false) {
        const request = ++libraryRequest;
        loadingState.hidden = libraryLoaded;
        errorState.hidden = true;
        grid.setAttribute("aria-busy", "true");

        try {

            const response = await fetch(app.dataset.apiUrl, {
                signal: AbortSignal.timeout(15000),
                headers: {
                    "Accept": "application/json"
                }
            });

            if (request !== libraryRequest) return false;
            if (response.redirected || response.status === 401) {
                signInAgain();
                return false;
            }

            if (!response.ok) {
                throw new Error("Unable to load library");
            }

            const data = await response.json();
            if (request !== libraryRequest) return false;
            if (!Array.isArray(data?.games) || !Array.isArray(data.status_choices)) {
                throw new Error("Invalid library data");
            }

            games = data.games.map(game => ({
                ...game,
                addedAtTimestamp: typeof game.added_at === "string" && datedEntryFormat.test(game.added_at)
                    ? Date.parse(game.added_at) : NaN,
                genres: (game.genre || "").split(",")
                    .map(genre => genre.trim())
                    .filter(genre => genre && !["unknown", "steam game"].includes(genre.toLowerCase()))
            }));
            statusChoices = data.status_choices;

            updateGenreOptions();
            updateStats();
            updateHighlights();
            libraryLoaded = true;
            writeNeedsVerification = false;
            renderGames(preserveView);
            return true;

        } catch (error) {
            if (request !== libraryRequest) return false;
            if (preserveView && libraryLoaded) {
                errorMessage.textContent = "Could not refresh your library. Showing the last loaded games.";
                errorState.hidden = false;
                return false;
            }
            libraryLoaded = false;
            matchingGames = [];
            renderedCount = 0;
            observeRemainingGames();
            noResults.hidden = true;
            resultCount.textContent = "";
            grid.replaceChildren();
            errorMessage.textContent = "Unable to load your library.";
            errorState.hidden = false;

            console.error(error);
            return false;

        } finally {
            if (request === libraryRequest) {
                loadingState.hidden = true;
                grid.setAttribute("aria-busy", "false");
            }
        }
    }


    // POST DATA TO DJANGO
    async function sendPost(url, data, isApplied) {
        const unresolved = "Could not verify the change. Try again once your library can be refreshed.";
        if (writeNeedsVerification) {
            if (!await loadLibrary(true)) throw new Error(unresolved);
            if (isApplied()) return {reconciled: true};
        }
        let response, result;
        try {
            response = await fetch(url, {
                method: "POST",
                credentials: "same-origin",
                signal: AbortSignal.timeout(35000),
                headers: {
                    "X-CSRFToken": csrfToken,
                    "X-Requested-With": "XMLHttpRequest",
                    "Accept": "application/json",
                    "Content-Type": "application/x-www-form-urlencoded"
                },
                body: new URLSearchParams(data).toString()
            });
            result = await response.json().catch(() => null);
        } catch {
            // A request interrupted before its response may have been committed.
        }

        if (response?.redirected || response?.status === 401) {
            signInAgain();
            throw new Error("Sign in again to update your library.");
        }
        if (response?.ok && result?.success === true) return result;
        if (result?.success === false || (response?.status >= 400 && response.status < 500)) {
            throw new Error(result?.error || "Unable to update your library. Please try again.");
        }

        writeNeedsVerification = true;
        if (!await loadLibrary(true)) throw new Error(unresolved);
        if (isApplied()) return {reconciled: true};
        throw new Error("The change could not be confirmed. Please try again.");
    }

     // ADD STEAM GAME TO GAMEHUB
  async function addSteamGameToLibrary(game, button) {

    if (busy) return;

    busy = true;
    button.disabled = true;
    button.textContent = "Adding...";

    try {

        const result = await sendPost(
            game.add_to_library_url, {},
            () => games.some(item => item.steam_app_id === game.steam_app_id && item.status)
        );

        if (!result.reconciled) await loadLibrary(true);

    } catch (error) {

        button.disabled = false;
        button.textContent = "+ Add to GameHub";

        console.error(error);

        alert(error.message);

    } finally {

        busy = false;

    }
 }

    // CLOSE MODALS
    function closeModals() {

        if (busy) return;

        editModal.hidden = true;
        removeModal.hidden = true;
        selectedGame = null;
    }


    // OPEN EDIT MODAL
    function openEditModal(game) {
        if (busy) return;

        selectedGame = game;
        editTitle.textContent = game.title;
        editError.hidden = true;

        statusSelect.replaceChildren();

        statusChoices.forEach(choice => {

            const option = document.createElement("option");
            option.value = choice.value;
            option.textContent = choice.label;

            statusSelect.appendChild(option);
        });

        statusSelect.value = game.status;

        editModal.hidden = false;
        statusSelect.focus({ preventScroll: true });
    }


    // SAVE STATUS
    editSave.addEventListener("click", async () => {

        if (!selectedGame || busy) return;

        busy = true;
        editSave.disabled = true;
        editSave.textContent = "Saving...";
        editError.hidden = true;

        try {
            const gameId = selectedGame.id;
            const status = statusSelect.value;
            const result = await sendPost(
                selectedGame.edit_url, {status},
                () => games.some(game => game.id === gameId && game.status === status)
            );

            const entry = games.find(game => game.id === gameId);
            if (!result.reconciled && entry) {
                entry.status = result.status;
                entry.status_display = result.status_display;
            }

            busy = false;
            closeModals();
            updateStats();
            renderGames(true);

        } catch (error) {

            editError.textContent = error.message;

            editError.hidden = false;
            console.error(error);

        } finally {

            busy = false;
            editSave.disabled = false;
            editSave.textContent = "Save Changes";

        }
    });


    // OPEN REMOVE MODAL
    function openRemoveModal(game) {
        if (busy) return;

        selectedGame = game;
        removeError.hidden = true;

        removeDescription.textContent =
            `Are you sure you want to remove "${game.title}" from your library?`;

        removeModal.hidden = false;
        removeCancel.focus({ preventScroll: true });
    }


    // CONFIRM REMOVE
    removeConfirm.addEventListener("click", async () => {

        if (!selectedGame || busy) return;

        busy = true;
        removeConfirm.disabled = true;
        removeConfirm.textContent = "Removing...";
        removeError.hidden = true;

        try {

            const gameId = selectedGame.id;
            const result = await sendPost(selectedGame.remove_url, {},
                () => !games.some(game => game.id === gameId && game.status));
            if (!result.reconciled) await loadLibrary(true);

            busy = false;
            closeModals();

        } catch (error) {

            removeError.textContent = error.message;

            removeError.hidden = false;
            console.error(error);

        } finally {

            busy = false;
            removeConfirm.disabled = false;
            removeConfirm.textContent = "Remove Game";

        }
    });


    // CANCEL BUTTONS
    editCancel.addEventListener("click", closeModals);
    removeCancel.addEventListener("click", closeModals);


    // CLICK OUTSIDE MODAL
    [editModal, removeModal].forEach(modal => {

        modal.addEventListener("click", event => {
            if (event.target === modal) {
                closeModals();
            }
        });

    });


    // ESCAPE KEY
    document.addEventListener("keydown", event => {

        if (event.key === "Escape") {
            closeModals();
        }

    });


    function updateStatusButtons() {
        filterButtons.forEach(button => {
            const isActive = button.dataset.filter === activeFilter;
            button.classList.toggle("active", isActive);
            button.setAttribute("aria-pressed", String(isActive));
        });
    }

    const availableFilters = new Set(Array.from(filterButtons, button => button.dataset.filter));

    function restoreStatusFilter() {
        const url = new URL(window.location.href);
        const source = url.searchParams.get("platform");
        if (sourceSelect) sourceSelect.value = ["gamehub", "steam"].includes(source) ? source : "all";
        const status = url.searchParams.get("status");
        activeFilter = availableFilters.has(status) ? status : "all";
        if (status !== null && activeFilter === "all") {
            url.searchParams.delete("status");
            window.history.replaceState(window.history.state, "", url);
        }
        updateStatusButtons();
        renderGames();
    }

    function selectStatusFilter(status) {
        const url = new URL(window.location.href);
        const source = sourceSelect?.value || "all";
        if (source === "all") url.searchParams.delete("platform");
        else url.searchParams.set("platform", source);
        if (status === "all") url.searchParams.delete("status");
        else url.searchParams.set("status", status);
        if (url.href !== window.location.href) window.history.pushState(window.history.state, "", url);
        activeFilter = status;
        updateStatusButtons();
    }

    filterButtons.forEach(button => {
        button.addEventListener("click", () => {
            if (button.dataset.filter === activeFilter) return;
            selectStatusFilter(button.dataset.filter);
            renderGames();
        });
    });
    window.addEventListener("popstate", restoreStatusFilter);

    searchInput.addEventListener("input", () => renderGames());
    sortSelect.addEventListener("change", () => renderGames());
    sourceSelect?.addEventListener("change", () => {
        selectStatusFilter(activeFilter);
        renderGames();
    });
    genreSelect.addEventListener("change", () => {
        updateGenreOptions();
        renderGames();
    });

    clearFilters.addEventListener("click", () => {
        searchInput.value = "";
        if (sourceSelect) sourceSelect.value = "all";
        genreSelect.value = "";
        selectStatusFilter("all");
        updateGenreOptions();
        renderGames();
        searchInput.focus();
    });

    retry.addEventListener("click", () => loadLibrary(libraryLoaded));
    document.addEventListener("gamehub:steam-library-changed", () => loadLibrary(true));

    document.addEventListener("click", event => {
        for (const menu of grid.querySelectorAll(".library-action-menu[open]")) {
            if (!menu.contains(event.target)) menu.open = false;
        }
    });

    restoreStatusFilter();
    return loadLibrary();

});
