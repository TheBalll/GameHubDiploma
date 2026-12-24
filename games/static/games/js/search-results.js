
document.addEventListener("DOMContentLoaded", function () {
    const app = document.getElementById("search-page-app");

    if (!app) return;

    const searchInput = document.getElementById("search-page-query");
    const genreSelect = document.getElementById("search-page-genre");
    const sortSelect = document.getElementById("search-page-sort");
    const resultsGrid = document.getElementById("search-page-grid");
    const resultCount = document.getElementById("search-page-count");
    const searchForm = document.getElementById("search-page-form");

    const apiUrl = app.dataset.apiUrl;
    const loginUrl = app.dataset.loginUrl;
    const canImport = app.dataset.canImport === "true";

    if (
        !searchInput ||
        !genreSelect ||
        !sortSelect ||
        !resultsGrid ||
        !resultCount ||
        !searchForm ||
        !apiUrl
    ) {
        console.error("GameHub search elements are missing.");
        return;
    }

    // INITIAL FILTER VALUES
    const initialParams = new URLSearchParams(
        window.location.search
    );

    let initialGenre = initialParams.get("genre") || "";
    const activeFilters = document.getElementById("search-active-filters");
    const clearFilters = document.getElementById("search-clear-filters");
    let restoreVersion = 0;
    let restoring = false;
    if ("scrollRestoration" in window.history) window.history.scrollRestoration = "manual";

    sortSelect.value = initialParams.get("sort") || "title";

    if (!sortSelect.value) {
        sortSelect.value = "title";
    }

    // SEARCH STATE
    let genresLoaded = Boolean(app.dataset.page);
    let currentController = null;
    let debounceTimer = null;

    // PAGINATION STATE
    let currentPage = 0;
    let hasNextPage = false;
    let isLoading = false;
    let searchVersion = 0;
    let retryLoadMore = false;
    const pagination = document.getElementById("catalog-pagination");
    if (pagination) pagination.hidden = true;
    if (clearFilters) clearFilters.hidden = false;

    // INFINITE SCROLL TRIGGER
    const loadMoreTrigger = document.createElement("div");

    loadMoreTrigger.id = "search-load-more";
    loadMoreTrigger.style.minHeight = "40px";
    loadMoreTrigger.style.textAlign = "center";
    loadMoreTrigger.style.padding = "20px";
    loadMoreTrigger.setAttribute("aria-live", "polite");

    resultsGrid.insertAdjacentElement(
        "afterend",
        loadMoreTrigger
    );

    // RETRY BUTTON
    const retryButton = document.createElement("button");

    retryButton.type = "button";
    retryButton.className = "gh-button-ui";
    retryButton.textContent = "Try Again";
    retryButton.style.display = "none";

    loadMoreTrigger.appendChild(retryButton);

    function setLoadingMessage(message) {
        retryButton.style.display = "none";
        loadMoreTrigger.replaceChildren();

        if (message) {
            loadMoreTrigger.textContent = message;
        }
    }

    function showRetryButton(loadMore, text) {
        retryLoadMore = loadMore;
        loadMoreTrigger.replaceChildren();

        const message = document.createElement("p");
        message.textContent = text;

        retryButton.style.display = "inline-block";

        loadMoreTrigger.appendChild(message);
        loadMoreTrigger.appendChild(retryButton);
    }

    // CREATE A GAME CARD
    function createGameCard(game) {
        const isExternal =
            game.source === "igdb" ||
            game.source === "steam";

        const card = document.createElement(
            isExternal ? "div" : "a"
        );

        card.className = "gh-result-card gh-panel";

        if (!isExternal) {
            card.href = game.url;
        }

        // GAME COVER
        const imageContainer = document.createElement("div");
        imageContainer.className = "gh-result-cover";

        if (game.image) {
            const image = document.createElement("img");

            image.src = game.image;
            image.alt = "";
            image.loading = "lazy";

            imageContainer.appendChild(image);
        } else {
            imageContainer.textContent = "No image available";
        }

        // GAME INFORMATION
        const content = document.createElement("div");
        content.className = "gh-result-copy";

        const genre = document.createElement("span");
        genre.className = "gh-result-genre";
        genre.textContent = game.genre || "Unknown";

        const title = document.createElement("h2");
        title.textContent = game.title;

        const description = document.createElement("p");
        description.textContent =
            `${game.developer || "Unknown"} • ${game.release_year || "N/A"}`;

        content.appendChild(title);
        content.appendChild(genre);
        content.appendChild(description);

        // VIEW GAME
        if (isExternal && !canImport) {
            const link = document.createElement("a");
            link.className = "gh-button-ui";
            link.href = game.store_url || loginUrl;
            link.textContent = game.store_url ? "View Game" : "Sign In";
            content.appendChild(link);
        } else if (isExternal) {
            const button = document.createElement("button");

            button.type = "button";
            button.className = "gh-button-ui";
            button.textContent = "View Game";

            button.addEventListener("click", async function () {
                button.disabled = true;
                button.textContent = "Opening...";

                try {
                    const csrfToken = document.querySelector(
                        "#game-import-csrf-form input[name='csrfmiddlewaretoken']"
                    )?.value;

                    if (!csrfToken) {
                        throw new Error("CSRF token not found");
                    }

                    const importUrl = game.source === "steam"
                        ? `/games/import-steam/${game.id}/`
                        : `/games/import-igdb/${game.id}/`;

                    const response = await fetch(importUrl, {
                        method: "POST",
                        credentials: "same-origin",
                        headers: {
                            "X-CSRFToken": csrfToken,
                            "Accept": "application/json"
                        }
                    });

                    if (response.status === 401) {
                        window.location.href = loginUrl;
                        return;
                    }

                    if (!response.ok) {
                        throw new Error(
                            `Could not open game (${response.status})`
                        );
                    }

                    const data = await response.json();

                    if (!data.success || !data.url) {
                        throw new Error("Invalid response");
                    }

                    window.location.href = data.url;

                } catch (error) {
                    console.error(error);

                    button.disabled = false;
                    button.textContent = "Try Again";
                }
            });

            content.appendChild(button);
            if (game.community_url) {
                const community = document.createElement("a");
                community.href = game.community_url;
                community.className = "gh-button-ui";
                community.textContent = "Game Community";
                content.appendChild(community);
            }

        } else {
            const viewGame = document.createElement("span");

            viewGame.className = "gh-button-ui";
            viewGame.textContent = "View Game";

            content.appendChild(viewGame);
        }

        card.appendChild(imageContainer);
        card.appendChild(content);

        const group = game.group_preview;
        if (!isExternal && group) {
            const pair = document.createElement("article");
            pair.className = "catalog-pair";
            const link = document.createElement("a");
            link.className = "catalog-social";
            link.href = group.url;
            const label = document.createElement("strong");
            link.setAttribute("aria-label", "Community for " + game.title + (group.joined ? ", joined" : ""));
            label.textContent = group.joined ? "✓ Community →" : "Community →";
            const stats = document.createElement("span");
            stats.textContent = (group.joined ? "Joined · " : "") + `${group.members} member${group.members === 1 ? "" : "s"}`;
            if (group.recent) stats.textContent += ` · ${group.recent} new in 7d`;
            link.append(label, stats);
            pair.append(card, link);
            return pair;
        }
        return card;
    }

    // SHOW EMPTY OR ERROR MESSAGE
    function showMessage(titleText, messageText) {
        resultsGrid.replaceChildren();

        const container = document.createElement("div");
        container.className = "gh-state gh-state--empty gh-results-message";

        const title = document.createElement("h2");
        title.textContent = titleText;

        const message = document.createElement("p");
        message.textContent = messageText;

        container.appendChild(title);
        container.appendChild(message);

        resultsGrid.appendChild(container);
    }

    // FILL GENRE FILTER FROM SQLITE
    function populateGenres(genres) {
        if (genresLoaded) return;

        genres.forEach(function (genre) {
            const option = document.createElement("option");

            option.value = genre;
            option.textContent = genre;

            genreSelect.appendChild(option);
        });

        genreSelect.value = initialGenre;
        genresLoaded = true;
    }

    // UPDATE BROWSER URL
    function updateBrowserUrl(query, genre, sort, record, position) {
        const pageUrl = new URL(window.location.href);

        if (query) {
            pageUrl.searchParams.set("q", query);
        } else {
            pageUrl.searchParams.delete("q");
        }

        if (genre) {
            pageUrl.searchParams.set("genre", genre);
        } else {
            pageUrl.searchParams.delete("genre");
        }

        if (sort !== "title") {
            pageUrl.searchParams.set("sort", sort);
        } else {
            pageUrl.searchParams.delete("sort");
        }

        pageUrl.searchParams.delete("page");

        if (record && pageUrl.href !== window.location.href) {
            window.history.replaceState({...window.history.state, searchPosition: position}, "");
            window.history.pushState(null, "", pageUrl);
        }
    }

    function showFilters(query, genre, sort) {
        const filters = [query && `Search: ${query}`, genre && `Genre: ${genre}`,
            sort !== "title" && `Sort: ${sortSelect.selectedOptions[0]?.textContent}`].filter(Boolean);
        if (activeFilters) {
            activeFilters.textContent = filters.join(" | ");
            activeFilters.hidden = filters.length === 0;
        }
        if (clearFilters) clearFilters.disabled = filters.length === 0;
    }

    // LOAD GAMES WITH PAGINATION
    async function loadGames(loadMore = false, record = false, startPage = 1) {
        const previousPosition = {page: currentPage, top: window.scrollY};
        if (loadMore) {
            if (isLoading || !hasNextPage) {
                return;
            }
        } else {
            searchVersion++;

            if (currentController) {
                currentController.abort();
            }

            currentPage = 0;
            hasNextPage = false;

            resultsGrid.replaceChildren();
            setLoadingMessage("");
        }

        const version = searchVersion;
        const controller = new AbortController();

        currentController = controller;
        isLoading = true;

        const nextPage = loadMore
            ? currentPage + 1
            : startPage;

        const query = searchInput.value.trim();

        const genre = genresLoaded
            ? genreSelect.value
            : initialGenre;

        const sort = sortSelect.value;

        const params = new URLSearchParams();

        params.set("format", "json");
        params.set("page", String(nextPage));

        if (query) {
            params.set("q", query);
        }

        if (genre) {
            params.set("genre", genre);
        }

        params.set("sort", sort);

        if (!loadMore) {
            updateBrowserUrl(query, genre, sort, record, previousPosition);
            showFilters(query, genre, sort);
        }

        if (!loadMore) {
            resultCount.textContent = "Loading games...";
        }

        setLoadingMessage("Loading games...");
        resultsGrid.setAttribute("aria-busy", "true");

        // A slow provider should not block first-page catalog matches.
        const preview = new AbortController();
        let showingLocal = false;
        const slowSearch = setTimeout(async () => {
            if (version !== searchVersion || currentController !== controller) return;
            setLoadingMessage("Still searching. You can change the filters or clear your search.");
            if (!query || genre || loadMore || nextPage !== 1) return;
            try {
                const local = new URLSearchParams(params);
                local.set("scope", "local");
                const response = await fetch(`${apiUrl}?${local}`, {
                    signal: preview.signal, headers: {"Accept": "application/json"}
                });
                if (!response.ok) return;
                const data = await response.json();
                if (preview.signal.aborted || version !== searchVersion ||
                    currentController !== controller || !data.games?.length) return;
                resultsGrid.replaceChildren(...data.games.map(game => createGameCard(game)));
                showingLocal = true;
                resultCount.textContent = "GameHub results · checking other sources…";
                setLoadingMessage("");
            } catch {
                // The full request owns error and retry handling.
            }
        }, 650);
        try {
            const response = await fetch(
                `${apiUrl}?${params.toString()}`,
                {
                    signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
                    headers: {
                        "Accept": "application/json"
                    }
                }
            );

            if (!response.ok) {
                throw new Error(
                    `Failed to load games (${response.status})`
                );
            }

            const data = await response.json();

            // IGNORE OLD SEARCH RESPONSES
            if (version !== searchVersion) {
                return;
            }
            if (!Array.isArray(data?.games) || !Array.isArray(data.genres)) {
                throw new Error("Invalid search response");
            }

            populateGenres(data.genres);

            if (!loadMore) {
                resultsGrid.replaceChildren();
            }

            if (data.games.length === 0 && !loadMore) {
                showMessage(
                    data.external_unavailable ? "External search is temporarily unavailable" : "No games found",
                    data.external_unavailable ? "Try again in a moment." : "Try another search or filter."
                );
            } else {
                const fragment = document.createDocumentFragment();

                data.games.forEach(function (game) {
                    fragment.appendChild(
                        createGameCard(game)
                    );
                });

                resultsGrid.appendChild(fragment);
            }

            currentPage = data.page;
            hasNextPage = data.has_next;

            resultCount.textContent =
                `${data.count} game${data.count === 1 ? "" : "s"} found`;
            if (data.external_unavailable) {
                resultCount.textContent += ". Some search sources are temporarily unavailable.";
            }

            setLoadingMessage("");
            if (data.external_unavailable && !loadMore && data.games.length === 0) {
                showRetryButton(false, "Some search sources are temporarily unavailable.");
            }



        } catch (error) {
            if (error.name === "AbortError") {
                return;
            }

            if (version !== searchVersion) {
                return;
            }

            console.error(error);

            if (showingLocal) {
                resultCount.textContent = "Showing local matches only";
                showRetryButton(false, "Other sources did not respond.");
            } else if (!loadMore) {
                resultCount.textContent = "Unable to load games";

                showMessage(
                    "Something went wrong",
                    "Please try again."
                );

                showRetryButton(false, "Could not load games.");
            } else {
                showRetryButton(true, "Could not load more games.");
            }

        } finally {
            clearTimeout(slowSearch);
            preview.abort();
            // ONLY THE CURRENT REQUEST MAY RESET LOADING
            if (
                version === searchVersion &&
                currentController === controller
            ) {
                isLoading = false;

                resultsGrid.setAttribute(
                    "aria-busy",
                    "false"
                );
            }
        }
    }

    // RETRY FAILED PAGE
    retryButton.addEventListener("click", function () {
        if (!isLoading) {
            loadGames(retryLoadMore);
        }
    });

    // AUTOMATIC INFINITE SCROLL
    const observer = new IntersectionObserver(
        function (entries) {
            if (restoring || !entries[0].isIntersecting) {
                return;
            }

            // Do not automatically retry failed requests.
            if (retryButton.style.display === "inline-block") {
                return;
            }

            loadGames(true);
        },
        {
            rootMargin: "300px 0px",
            threshold: 0
        }
    );

    observer.observe(loadMoreTrigger);

    // SEARCH WHILE TYPING
    searchInput.addEventListener("input", function () {
        clearTimeout(debounceTimer);

        debounceTimer = setTimeout(function () {
            loadGames(false, true);
        }, 300);
    });

    // CHANGE GENRE
    genreSelect.addEventListener("change", function () {
        clearTimeout(debounceTimer);
        loadGames(false, true);
    });

    // CHANGE SORTING
    sortSelect.addEventListener("change", function () {
        clearTimeout(debounceTimer);
        loadGames(false, true);
    });

    // HANDLE ENTER KEY
    searchForm.addEventListener("submit", function (event) {
        event.preventDefault();

        clearTimeout(debounceTimer);
        loadGames(false, true);
    });

    clearFilters?.addEventListener("click", () => {
        clearTimeout(debounceTimer);
        searchInput.value = "";
        initialGenre = "";
        genreSelect.value = "";
        sortSelect.value = "title";
        loadGames(false, true);
        searchInput.focus();
    });

    async function restoreResults(useRenderedCatalog = false) {
        const restoration = ++restoreVersion;
        restoring = true;
        const saved = window.history.state?.searchPosition;
        const bookmarkPage = Number(new URLSearchParams(window.location.search).get("page"));
        const startPage = Number.isSafeInteger(bookmarkPage) && bookmarkPage > 0 ? bookmarkPage : 1;
        if (useRenderedCatalog && app.dataset.page && !searchInput.value.trim()) {
            currentPage = Number(app.dataset.page);
            hasNextPage = app.dataset.hasNext === "true";
            showFilters("", genreSelect.value, sortSelect.value);
        } else {
            const loading = loadGames(false, false, startPage);
            const version = searchVersion;
            await loading;
            if (version !== searchVersion) {
                if (restoration === restoreVersion) restoring = false;
                return;
            }
        }
        const version = searchVersion;
        while (version === searchVersion && hasNextPage && currentPage < saved?.page) {
            const page = currentPage;
            await loadGames(true);
            if (currentPage === page) break;
        }
        if (version === searchVersion && saved) window.scrollTo({top: saved.top, behavior: "instant"});
        if (restoration !== restoreVersion) return;
        restoring = false;
        observer.unobserve?.(loadMoreTrigger);
        observer.observe(loadMoreTrigger);
    }

    window.addEventListener?.("pagehide", () => {
        window.history.replaceState({...window.history.state, searchPosition: {page: currentPage, top: window.scrollY}}, "");
    });
    window.addEventListener?.("popstate", () => {
        clearTimeout(debounceTimer);
        const params = new URLSearchParams(window.location.search);
        searchInput.value = params.get("q") || "";
        initialGenre = params.get("genre") || "";
        genreSelect.value = initialGenre;
        sortSelect.value = params.get("sort") || "title";
        if (!sortSelect.value) sortSelect.value = "title";
        restoreResults();
    });

    restoreResults(true);
});
