(() => {
    let board = document.querySelector("#discussions");
    if (!board) return;
    // Keep the initial visible when an avatar is missing, including after paging.
    document.addEventListener("error", event => {
        if (event.target.matches?.(".gh-byline-avatar img")) event.target.remove();
    }, true);
    for (const image of board.querySelectorAll(".gh-byline-avatar img")) {
        if (image.complete && !image.naturalWidth) image.remove();
    }
    if (!window.fetch) return;
    const notice = document.querySelector("#discussion-status");
    const headers = {"X-Discussion-Owner": board.dataset.owner};
    let busy = false;
    let timer;
    function announce(text, temporary = false) {
        clearTimeout(timer);
        notice.textContent = text;
        if (temporary) timer = setTimeout(() => notice.textContent = "", 4500);
    }

    async function request(url, body) {
        const response = await fetch(url, {
            method: body ? "POST" : "GET", body, headers, cache: "no-store", mode: "same-origin",
        });
        if (response.redirected || response.status === 403) {
            board.replaceChildren();
            throw new Error("Session or permissions changed. Reload this page.");
        }
        if (!response.ok) {
            if ([400, 409].includes(response.status) && response.headers.get("content-type")?.startsWith("text/plain")) {
                throw new Error(await response.text());
            }
            throw new Error("Content unavailable. Refresh and retry.");
        }
        return response;
    }

    async function load(url, append = false) {
        const response = await request(url);
        const doc = new DOMParser().parseFromString(await response.text(), "text/html");
        const next = doc.querySelector("#discussions");
        if (!next || next.dataset.owner !== board.dataset.owner || next.dataset.gameId !== board.dataset.gameId) {
            throw new Error("Reload to continue.");
        }
        if (append) {
            if (next.dataset.sort !== board.dataset.sort || next.dataset.topic !== board.dataset.topic ||
                Number(next.dataset.page) !== Number(board.dataset.page) + 1) {
                board.querySelector("[data-pages]").replaceChildren();
                return;
            }
            const list = board.querySelector("[data-entries]");
            for (const entry of next.querySelectorAll("[data-entries] > article")) {
                if (!document.getElementById(entry.id)) list.append(entry);
            }
            next.querySelector("[data-previous]")?.remove();
            board.querySelector("[data-pages]").replaceWith(next.querySelector("[data-pages]"));
            board.dataset.page = next.dataset.page;
            return;
        }
        board.replaceWith(next);
        board = next;
        for (const selector of [".gh-activity", "[data-group-stats]", ".ld-panel"]) {
            const panel = doc.querySelector(selector);
            if (panel && selector !== ".ld-panel") document.querySelector(selector)?.replaceWith(panel);
            if (panel && selector === ".ld-panel" && !panel.querySelector("dialog")) {
                document.querySelector(".ld-panel")?.replaceWith(panel);
            }
        }
    }

    const observer = "IntersectionObserver" in window ? new IntersectionObserver(entries => {
        if (entries.some(e => e.isIntersecting && e.target.isConnected)) more();
    }, {rootMargin: "160px"}) : null;
    function watch() {
        const link = board.querySelector("[data-more]");
        if (link) observer?.observe(link);
    }
    async function perform(task) {
        if (busy) return;
        busy = true;
        observer?.disconnect();
        board.setAttribute("aria-busy", "true");
        try {
            await task();
            watch();
        } catch (error) {
            announce(error instanceof TypeError ? "Connection interrupted. Refresh to check the latest changes." : error.message);
        } finally {
            busy = false;
            board.removeAttribute("aria-busy");
        }
    }
    function more() {
        const link = board.querySelector("[data-more]");
        if (link) perform(() => load(link.href, true));
    }
    document.addEventListener("click", event => {
        const link = event.target.closest("#discussions a:is([data-thread], [data-more], [data-previous])");
        if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button) return;
        event.preventDefault();
        if (link.hasAttribute("data-more")) return more();
        perform(async () => {
            await load(link.href);
            history.pushState({discussion: true}, "", link.href);
            board.scrollIntoView();
        });
    });
    window.addEventListener("popstate", () => {
        if (busy) location.reload();
        else perform(() => load(location.href));
    });
    document.addEventListener("toggle", event => {
        if (event.target.matches?.(".gh-reply[open]")) event.target.querySelector("textarea").focus();
    }, true);
    document.addEventListener("input", event => {
        if (!event.target.matches(".gh-reply textarea")) return;
        const field = event.target;
        field.form.querySelector("[data-count]").textContent = field.value.length + " / " + field.maxLength;
        field.form.querySelector("[data-reply-error]").textContent = "";
    });
    function closeReply(box) {
        box.querySelector("form").reset();
        box.querySelector("[data-count]").textContent = "0 / 2000";
        box.querySelector("[data-reply-error]").textContent = "";
        box.open = false;
        box.querySelector("summary").focus({preventScroll: true});
    }
    document.addEventListener("click", event => {
        if (event.target.matches(".gh-reply [data-cancel]")) closeReply(event.target.closest("details"));
    });
    document.addEventListener("keydown", event => {
        const box = event.target.closest(".gh-reply[open]");
        if (box && event.key === "Escape" && !busy) {
            box.open = false;
            box.querySelector("summary").focus();
        }
    });
    document.addEventListener("submit", event => {
        if (!board.contains(event.target) || !event.submitter) return;
        event.preventDefault();
        const form = event.target;
        const button = event.submitter;
        const body = new FormData(form);
        body.set("action", button.value);
        const action = button.value;
        if (action === "comment") {
            const box = form.closest(".gh-reply");
            const field = form.querySelector("textarea");
            const error = form.querySelector("[data-reply-error]");
            if (!field.value.trim() || busy) {
                error.textContent = busy ? "Please wait a moment and try again." : "Write a reply first.";
                field.focus();
                return;
            }
            perform(async () => {
                button.disabled = field.readOnly = form.querySelector("[data-cancel]").disabled = true;
                button.textContent = "Posting…";
                error.textContent = "";
                try {
                    const response = await request(location.href, body);
                    await response.json();
                } catch (failure) {
                    error.textContent = failure instanceof TypeError ? "Connection interrupted. Check before retrying." : failure.message;
                    throw failure;
                } finally {
                    button.disabled = field.readOnly = form.querySelector("[data-cancel]").disabled = false;
                    button.textContent = "Post reply";
                }
                closeReply(box);
                const url = new URL(location.href);
                url.searchParams.delete("page");
                try {
                    await load(url);
                } catch {
                    announce("Reply published. Refresh to see it.");
                    return;
                }
                history.replaceState({discussion: true}, "", url);
                const summary = board.querySelector(".gh-reply summary");
                summary?.focus({preventScroll: true});
                board.querySelector(".gh-reply-bar").scrollIntoView({block: "nearest"});
                board.querySelector("[data-entries] article")?.scrollIntoView({block: "nearest"});
                announce("Reply posted.", true);
            });
            return;
        }
        perform(async () => {
            const result = await (await request(location.href, body)).json();
            if (action === "like" || action === "unlike") {
                button.value = result.liked ? "unlike" : "like";
                button.setAttribute("aria-pressed", String(result.liked));
                button.querySelector("[data-like-label]").textContent = result.liked ? "Liked" : "Like";
                button.querySelector("[data-likes]").textContent = result.likes;
            } else if (action === "report") {
                const label = document.createElement("small");
                label.className = "gh-reported";
                label.textContent = "Reported";
                form.closest("details").replaceWith(label);
            } else {
                const url = new URL(location.href);
                url.searchParams.delete("page");
                if (action === "post") {
                    url.searchParams.delete("discuss");
                    url.searchParams.set("sort", "latest");
                }
                if (board.dataset.topic && !body.has("comment_id") && ["edit", "remove", "uphold", "hide_spam"].includes(action)) {
                    url.searchParams.delete("topic");
                }
                url.hash = "discussions";
                await load(url);
                history.replaceState({discussion: true}, "", url);
                board.scrollIntoView();
            }
            announce(result.message, true);
        });
    });
    watch();
})();
