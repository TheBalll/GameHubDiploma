(() => {
    const feed = document.querySelector("[data-feed-owner]");
    if (!feed) return;

    feed.querySelectorAll(".feed-write, .feed-actions").forEach(control => control.hidden = false);
    feed.querySelectorAll(".feed-author img").forEach(image => {
        image.addEventListener("error", () => image.remove(), {once: true});
        if (image.complete && !image.naturalWidth) image.remove();
    });

    function toggleReply(button, open) {
        const panel = document.getElementById(button.getAttribute("aria-controls"));
        panel.hidden = !open;
        button.setAttribute("aria-expanded", String(open));
        if (open) panel.elements.content.focus();
        else button.focus();
    }

    feed.addEventListener("click", event => {
        const button = event.target.closest(".feed-reply");
        if (button) toggleReply(button, button.getAttribute("aria-expanded") !== "true");
    });

    feed.addEventListener("submit", async event => {
        event.preventDefault();
        const form = event.target;
        const button = form.querySelector("button");
        if (button.disabled) return;
        const data = new FormData(form);
        const action = form.dataset.action;
        data.set("action", action);
        const url = data.get("destination") || form.action;
        data.delete("destination");
        const status = form.querySelector('[role="status"]');
        status.textContent = "";
        button.disabled = true;
        const fields = form.querySelectorAll("textarea, select, input:not([type=hidden])");
        fields.forEach(field => field.disabled = true);
        try {
            const response = await fetch(url, {
                method: "POST", body: data, mode: "same-origin", redirect: "error",
                headers: {"X-Discussion-Owner": feed.dataset.feedOwner}
            });
            if (!response.ok) {
                status.textContent = [400, 409].includes(response.status) &&
                    response.headers.get("content-type")?.startsWith("text/plain")
                    ? await response.text() : "Could not save. Refresh to check your access.";
                return;
            }
            const result = await response.json();
            if (action === "post") {
                form.reset();
                location.reload();
            } else if (action === "comment") {
                const article = form.closest("article");
                const reply = article.querySelector(".feed-reply");
                reply.querySelector("b").textContent = Number(reply.querySelector("b").textContent) + 1;
                article.querySelector(".feed-success").textContent = "You replied · " + data.get("content");
                form.reset();
                toggleReply(reply, false);
            } else {
                form.dataset.action = result.liked ? "unlike" : "like";
                button.setAttribute("aria-pressed", String(result.liked));
                button.querySelector("span").textContent = result.liked ? "Liked" : "Like";
                button.querySelector("b").textContent = result.likes;
            }
        } catch {
            status.textContent = "Save not confirmed. Check your connection and refresh before retrying.";
        } finally {
            fields.forEach(field => field.disabled = false);
            button.disabled = false;
        }
    });
})();

// Refresh only suggestions so a draft in the feed stays intact.
document.addEventListener("submit", async event => {
    const form = event.target;
    if (!form.matches("#suggestions .pick-choice") || !event.submitter) return;
    event.preventDefault();
    const section = form.closest("#suggestions");
    if (section.hasAttribute("aria-busy")) return;
    const data = new FormData(form);
    data.set("choice", event.submitter.value);
    const status = section.querySelector("[role=status]");
    section.setAttribute("aria-busy", "true");
    status.textContent = "Updating…";
    try {
        const response = await fetch(form.action, {method: "POST", body: data, mode: "same-origin", cache: "no-store"});
        if (!response.ok) throw new Error("Suggestions unavailable");
        const doc = new DOMParser().parseFromString(await response.text(), "text/html");
        const next = doc.querySelector("#suggestions");
        if (!next || next.dataset.owner !== section.dataset.owner) throw new Error("Session changed");
        section.replaceWith(next);
        next.focus({preventScroll: true});
    } catch {
        status.textContent = "Update not confirmed. Refresh to check your suggestions.";
    } finally {
        section.removeAttribute("aria-busy");
    }
});
