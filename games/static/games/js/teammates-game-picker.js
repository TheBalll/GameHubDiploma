(() => {
    const form = document.querySelector("[data-team-editor]");
    const search = form?.querySelector("[data-game-search]");
    if (!search) return;
    const field = form.elements.namedItem("game_id");
    const catalog = JSON.parse(document.getElementById("teammate-editor-games").textContent);
    const wrapper = search.closest("[data-game-search-wrap]");
    const note = wrapper.querySelector("[data-game-search-note]");
    const list = wrapper.querySelector("[role=listbox]");
    const retry = wrapper.querySelector("button");
    const details = form.querySelector("[data-editor-details]");
    const change = form.querySelector("[data-change-game]");
    const clear = form.querySelector("[data-clear-game]");
    let active;
    let timer;
    let index = -1;

    function reset() {
        clearTimeout(timer);
        active?.abort();
        active = null;
        list.replaceChildren();
        list.hidden = retry.hidden = true;
        note.textContent = "";
        index = -1;
        search.setAttribute("aria-expanded", "false");
        search.removeAttribute("aria-activedescendant");
    }

    function choose(id) {
        reset();
        field.value = id;
        search.value = "";
        wrapper.hidden = Boolean(id);
        field.dispatchEvent(new Event("change", {bubbles: true}));
        if (id) details.focus({preventScroll: true});
        else search.focus();
    }

    async function lookup() {
        reset();
        const q = search.value.trim();
        if (!q) return;
        const controller = new AbortController();
        active = controller;
        note.textContent = "Searching…";
        try {
            const url = new URL(wrapper.dataset.url, location.origin);
            url.searchParams.set("q", q);
            const response = await fetch(url, {headers: {Accept: "application/json"}, cache: "no-store",
                signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)])});
            if (!response.ok || response.redirected) throw new Error();
            const data = await response.json();
            if (active !== controller) return;
            for (const id of data.games) {
                const game = catalog[id];
                if (!game) continue;
                const row = document.createElement("li");
                row.id = "game-option-" + id;
                row.setAttribute("role", "option");
                row.dataset.id = id;
                if (game.cover) {
                    const image = document.createElement("img");
                    image.alt = "";
                    image.src = game.cover;
                    row.append(image);
                }
                const info = document.createElement("span");
                const title = document.createElement("strong");
                title.textContent = game.title;
                const details = document.createElement("small");
                details.textContent = [game.year, game.genre].filter(Boolean).join(" · ");
                info.append(title, details);
                row.append(info);
                row.addEventListener("mousedown", event => event.preventDefault());
                row.addEventListener("click", () => choose(id));
                list.append(row);
            }
            list.hidden = !list.children.length;
            search.setAttribute("aria-expanded", String(!list.hidden));
            note.textContent = list.hidden ? "No games found. Try a different name." : "Select a game or use the arrow keys.";
        } catch {
            if (active !== controller) return;
            note.textContent = "Could not load games. Check your connection or sign in again.";
            retry.hidden = false;
        }
    }

    search.addEventListener("input", () => {
        reset();
        timer = setTimeout(lookup, 250);
    });
    search.addEventListener("keydown", event => {
        if (event.key === "Escape") {
            reset();
            search.value = "";
            if (field.value) {
                wrapper.hidden = true;
                change.focus({preventScroll: true});
            }
            return;
        }
        if (!["ArrowDown", "ArrowUp", "Enter"].includes(event.key)) return;
        event.preventDefault();
        const rows = [...list.children];
        if (!rows.length) return;
        if (event.key === "Enter") return choose(rows[Math.max(index, 0)].dataset.id);
        index = event.key === "ArrowDown" ? (index + 1) % rows.length : (index <= 0 ? rows.length : index) - 1;
        rows.forEach((row, i) => row.setAttribute("aria-selected", String(i === index)));
        search.setAttribute("aria-activedescendant", rows[index].id);
        rows[index].scrollIntoView({block: "nearest"});
    });
    retry.addEventListener("click", () => { search.focus(); lookup(); });
    change.addEventListener("click", () => { wrapper.hidden = false; search.focus(); });
    clear.addEventListener("click", () => choose(""));
    field.closest(".teammates-field").hidden = true;
    wrapper.hidden = Boolean(field.value);
    addEventListener("pagehide", reset);
})();
