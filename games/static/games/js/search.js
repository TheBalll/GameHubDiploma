const searchInput = document.getElementById('game-search');
const searchResults = document.getElementById('search-results');

if (searchInput && searchResults) {
    let activeSearch;

    function showSearchStatus(text) {
        const status = document.createElement('div');
        status.className = 'search-no-results';
        status.setAttribute('role', 'status');
        status.textContent = text;
        searchResults.replaceChildren(status);
        searchResults.classList.add('active');
    }

    searchInput.addEventListener('input', async function () {
        activeSearch?.abort();
        const query = searchInput.value.trim();
        if (!query) {
            searchResults.replaceChildren();
            searchResults.classList.remove('active');
            return;
        }

        const controller = new AbortController();
        activeSearch = controller;
        showSearchStatus('Searching?');
        let data;
        try {
            const response = await fetch('/search-games/?q=' + encodeURIComponent(query), {
                signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]),
            });
            if (!response.ok) throw new Error('Search failed');
            data = await response.json();
            if (!Array.isArray(data?.games) || data.games.some(game =>
                !Number.isInteger(game?.id) || game.id < 1 || typeof game.title !== 'string')) {
                throw new Error('Invalid search response');
            }
        } catch {
            if (!controller.signal.aborted) showSearchStatus('Search is temporarily unavailable.');
            return;
        } finally {
            if (activeSearch === controller) activeSearch = null;
        }
        if (controller.signal.aborted) return;
        if (!data.games.length) {
            showSearchStatus('No games found');
            return;
        }

        searchResults.replaceChildren();
        data.games.forEach(function (game) {
            const link = document.createElement('a');
            link.href = `/games/${game.id}/`;
            link.className = 'search-result-item';

            const title = document.createElement('span');
            title.className = 'search-result-title';
            title.textContent = game.title;

            const info = document.createElement('span');
            info.className = 'search-result-info';
            info.textContent = `${game.genre} • ${game.release_year || "Unknown"}`;

            link.appendChild(title);
            link.appendChild(info);

            searchResults.appendChild(link);
        });

        searchResults.classList.add('active');
    });

   searchInput.addEventListener('keydown', function (event) {
    if (event.key === 'Enter') {
        event.preventDefault();

        const query = searchInput.value.trim();

        if (query.length > 0) {
            window.location.href =
                `/search/?q=${encodeURIComponent(query)}`;
        }
    }
   });
}
