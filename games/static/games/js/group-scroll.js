(() => {
    const grid = document.querySelector("[data-group-list]");
    const footer = document.querySelector("[data-group-footer]");
    const more = footer?.querySelector("[data-group-more]");
    if (!grid || !more) return;

    const status = footer.querySelector('[role="status"]');
    const seen = new Set(Array.from(grid.children, card => card.dataset.game));
    let busy = false;
    const observer = "IntersectionObserver" in window
        ? new IntersectionObserver(entries => {
            if (entries.some(entry => entry.isIntersecting)) load();
        }, { rootMargin: "0px 0px 280px" })
        : null;

    async function load() {
        if (busy || !grid.dataset.next) return;
        busy = true;
        observer?.disconnect();
        grid.setAttribute("aria-busy", "true");
        status.textContent = "Loading communities… ";
        try {
            const response = await fetch(more.href, {
                headers: { "X-Group-Owner": grid.dataset.owner },
                cache: "no-store",
            });
            if (response.redirected || [401, 403, 404].includes(response.status)) {
                grid.replaceChildren();
                grid.dataset.next = "";
                more.hidden = true;
                status.textContent = "Session changed. Reload this page to continue.";
                return;
            }
            if (!response.ok) throw new Error();
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            const batch = doc.querySelector("[data-group-list]");
            if (!batch || batch.dataset.owner !== grid.dataset.owner) throw new Error();
            const nextPage = Number(batch.dataset.page);
            if (nextPage !== Number(grid.dataset.page) + 1 && batch.dataset.next) throw new Error();
            const cards = document.createDocumentFragment();
            for (const card of batch.querySelectorAll("[data-game]")) {
                if (seen.has(card.dataset.game)) continue;
                seen.add(card.dataset.game);
                cards.append(card);
            }
            grid.append(cards);
            grid.dataset.page = batch.dataset.page;
            grid.dataset.next = batch.dataset.next;
            if (grid.dataset.next) {
                more.href = grid.dataset.next;
                more.textContent = "Load more communities";
                status.textContent = "";
                observer?.observe(footer);
            } else {
                more.hidden = true;
                status.textContent = "All matching communities loaded.";
            }
        } catch {
            status.textContent = "Could not load communities. ";
            more.textContent = "Try again";
        } finally {
            busy = false;
            grid.setAttribute("aria-busy", "false");
        }
    }

    more.addEventListener("click", event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        load();
    });
    observer?.observe(footer);
})();
