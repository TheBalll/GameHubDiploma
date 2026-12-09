(function () {
    "use strict";

    function matchesGenre(metadata, genre) {
        return Boolean(genre && metadata.split(/\s+/).includes(genre));
    }

    function genreSummary(names, selected, matches) {
        if (!selected) return "The snapshot includes " + names.join(", ") + ".";
        if (!matches.length) return selected + " appears in the snapshot. No displayed popular game has verified metadata for this genre.";
        return selected + " appears in the snapshot and is a catalog genre for " + matches.join(", ") + ".";
    }

    function suggestedQuestion(templates, category, game) {
        const template = Object.hasOwn(templates, category) ? templates[category] : templates.general;
        return template && game ? template.replace("{game}", () => game) : "";
    }

    function filterURL(action, fields, origin) {
        const url = new URL(action, origin);
        url.search = new URLSearchParams(fields).toString();
        return url;
    }

    if (typeof module !== "undefined" && module.exports) {
        module.exports = { matchesGenre, genreSummary, suggestedQuestion, filterURL };
    }
    if (typeof document === "undefined") return;
    const root = document.querySelector("[data-community-root]");
    if (!root) return;

    const fragment = root.querySelector("[data-community-fragment]");
    const status = root.querySelector("[data-community-status]");
    const error = root.querySelector("[data-community-error]");
    const errorText = root.querySelector("[data-community-error-text]");
    const retry = root.querySelector("[data-community-retry]");
    let activeRead;
    let writing = false;
    let retryTimer;
    let genre = "";

    function announce(message) {
        status.textContent = message;
    }

    function clearError() {
        clearTimeout(retryTimer);
        retry.onclick = null;
        retry.disabled = false;
        retry.hidden = true;
        error.hidden = true;
    }

    function showError(message, attempt, wait = 0) {
        errorText.textContent = message;
        error.hidden = false;
        retry.hidden = !attempt;
        retry.onclick = attempt || null;
        if (attempt && wait) {
            retry.disabled = true;
            retryTimer = setTimeout(() => { retry.disabled = false; }, wait);
        }
    }

    function retryAfter(response) {
        const value = Number(response.headers.get("Retry-After"));
        return Number.isFinite(value) ? Math.min(Math.max(value, 0), 30) * 1000 : 0;
    }

    function showGenre() {
        const mosaic = fragment.querySelector("[data-genre-mosaic]");
        if (!mosaic) return;
        const buttons = Array.from(mosaic.querySelectorAll("[data-mosaic-genre]"));
        const selected = buttons.find(button => button.dataset.mosaicGenre === genre);
        if (!selected) genre = "";
        for (const button of buttons) {
            button.setAttribute("aria-pressed", String(button === selected));
        }
        const matches = [];
        for (const card of mosaic.querySelectorAll("[data-mosaic-game]")) {
            const match = matchesGenre(card.dataset.mosaicGame, genre);
            card.classList.toggle("community-highlight", match);
            card.classList.toggle("community-muted", Boolean(genre) && !match);
            if (match) matches.push(card.querySelector("[data-mosaic-title]").textContent.trim());
        }
        const clear = mosaic.querySelector("[data-mosaic-clear]");
        const display = mosaic.querySelector("[data-mosaic-status]");
        if (clear) clear.disabled = !genre;
        if (display) {
            display.textContent = genreSummary(
                buttons.map(button => button.dataset.genreName), selected?.dataset.genreName, matches,
            );
        }
    }

    function draftFields() {
        return ["title", "category", "content"].map(name => fragment.querySelector("[data-starter-" + name + "]"));
    }

    function syncStarter() {
        const picker = fragment.querySelector("[data-starter-game]");
        const button = fragment.querySelector("[data-starter-insert]");
        if (button) button.disabled = !picker?.value;
    }

    async function load(url, { historyMode = "", keepDraft = false, success = "" } = {}) {
        if (url.origin !== window.location.origin) return;
        if (activeRead) activeRead.abort();
        const controller = new AbortController();
        activeRead = controller;
        const mayRestore = keepDraft && url.pathname === window.location.pathname;
        clearError();
        fragment.setAttribute("aria-busy", "true");
        announce("Loading…");
        try {
            const response = await fetch(url, {
                headers: { "X-Community-Fragment": "1", Accept: "text/html" },
                cache: "no-store",
                signal: controller.signal,
            });
            if (activeRead !== controller) return;
            if (!response.ok || response.redirected) {
                const delay = retryAfter(response);
                if (response.status === 503 || response.status >= 500) {
                    announce(success);
                    showError("Could not load this section. Please try again.",
                        () => load(url, { historyMode, keepDraft, success }), delay);
                } else {
                    announce(success);
                    showError("This section is unavailable. Your access may have changed.");
                    if (response.status === 403 || response.status === 404) fragment.replaceChildren();
                }
                return;
            }
            const html = await response.text();
            if (activeRead !== controller) return;
            const draft = mayRestore ? draftFields().map(input => input?.value) : [];
            const previousGame = mayRestore ? fragment.querySelector("[data-starter-game]")?.selectedOptions[0] : null;
            if (historyMode === "push" && url.href !== window.location.href) window.history.pushState(null, "", url);
            fragment.innerHTML = html;
            if (mayRestore) {
                draftFields().forEach((input, index) => {
                    if (input && draft[index] !== undefined) input.value = draft[index];
                });
                const picker = fragment.querySelector("[data-starter-game]");
                if (picker && previousGame?.value) {
                    if (!Array.from(picker.options).some(option => option.value === previousGame.value)) {
                        picker.add(new Option(previousGame.text, previousGame.value));
                    }
                    picker.value = previousGame.value;
                }
            }
            syncStarter();
            showGenre();
            announce(success || "Updated.");
        } catch (failure) {
            if (failure.name === "AbortError" || activeRead !== controller) return;
            announce(success);
            showError("Could not connect. Please try again.", () => load(url, { historyMode, keepDraft, success }));
        } finally {
            if (activeRead === controller) {
                activeRead = null;
                fragment.setAttribute("aria-busy", "false");
            }
        }
    }

    async function submit(form, submitter) {
        if (writing) return;
        if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) return;
        const url = new URL(form.action, window.location.href);
        if (url.origin !== window.location.origin) return;
        const source = window.location.href;
        writing = true;
        if (activeRead) {
            activeRead.abort();
            activeRead = null;
            fragment.setAttribute("aria-busy", "false");
        }
        clearError();
        announce("Saving…");
        const values = new FormData(form);
        const button = submitter || form.querySelector("button[type=submit]");
        let coolingDown = false;
        if (button) button.disabled = true;
        try {
            const response = await fetch(url, {
                method: "POST",
                headers: { Accept: "application/json" },
                body: values,
                cache: "no-store",
            });
            const payload = await response.json().catch(() => ({}));
            if (source !== window.location.href) return;
            if (!response.ok) {
                announce("");
                const details = Object.values(payload.fields || {}).flat().join(" ");
                showError(details || payload.error || "Could not save your change.");
                const delay = retryAfter(response);
                if (delay && button) {
                    coolingDown = true;
                    setTimeout(() => { if (button.isConnected) button.disabled = false; }, delay);
                    return;
                }
                return;
            }
            if (payload.navigate) {
                const destination = new URL(payload.navigate, window.location.href);
                if (destination.origin === window.location.origin) {
                    if (destination.href === window.location.href) await load(destination, { success: payload.message });
                    else window.location.assign(destination);
                }
                return;
            }
            await load(new URL(source), { success: payload.message });
        } catch {
            if (source === window.location.href) {
                announce("");
                showError("Could not confirm the change. Reload this section before submitting again.",
                    () => load(new URL(source), { keepDraft: true }));
            }
        } finally {
            writing = false;
            if (button && !coolingDown) button.disabled = false;
        }
    }

    root.addEventListener("submit", event => {
        const form = event.target;
        if (form.matches("[data-community-filter]")) {
            event.preventDefault();
            if (writing) return;
            const url = filterURL(form.action, new FormData(form), window.location.href);
            load(url, { historyMode: "push", keepDraft: true });
        }
        if (form.matches("[data-community-action]")) {
            event.preventDefault();
            submit(form, event.submitter);
        }
    });

    root.addEventListener("click", event => {
        const link = event.target.closest("[data-community-load]");
        if (link && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
            event.preventDefault();
            if (!writing) load(new URL(link.href), { historyMode: "push", keepDraft: true });
            return;
        }
        const choice = event.target.closest("[data-mosaic-genre], [data-mosaic-clear]");
        if (choice) {
            genre = choice.dataset.mosaicGenre || "";
            showGenre();
            return;
        }
        if (event.target.closest("[data-starter-insert]")) {
            const game = fragment.querySelector("[data-starter-game]");
            const questions = fragment.querySelector("#community-starter-questions");
            const [title, category, content] = draftFields();
            if (!game?.value || !questions || !title || !category || !content) return;
            if (content.value && !window.confirm("Replace your current draft text with the suggested question?")) return;
            const gameTitle = game.selectedOptions[0].text;
            if (!title.value) title.value = gameTitle;
            content.value = suggestedQuestion(JSON.parse(questions.textContent), category.value, gameTitle);
            content.focus();
        }
    });

    root.addEventListener("change", event => {
        if (event.target.matches("[data-starter-game]")) syncStarter();
    });
    window.addEventListener("popstate", () => load(new URL(window.location.href), { keepDraft: true }));
    window.addEventListener("pageshow", event => {
        if (event.persisted) load(new URL(window.location.href), { keepDraft: true });
    });
}());
