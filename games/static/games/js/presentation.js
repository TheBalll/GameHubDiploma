// Handle unavailable catalog covers, including cards added after filtering.
(() => {
    const placeholder = document.currentScript.dataset.placeholder;
    document.addEventListener("error", event => {
        const image = event.target;
        if (!(image instanceof HTMLImageElement) || !image.src.startsWith("https://images.igdb.com/")) return;
        if (image.hasAttribute("data-card-cover")) return; // Recommendations have their own placeholder.
        image.addEventListener("load", () => { image.hidden = false; }, { once: true });
        image.src = placeholder;
    }, true);

    document.addEventListener("DOMContentLoaded", () => {
        const back = document.querySelector("[data-presentation-back]");
        if (!back || !document.referrer || history.length < 2) return;
        const previous = new URL(document.referrer);
        const scope = location.pathname.split("/")[1];
        if (previous.origin !== location.origin || !previous.pathname.startsWith("/" + scope + "/")) return;
        back.textContent = "Back";
        back.addEventListener("click", event => {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            history.back();
        });
    });

    // The first visit prepares an isolated catalog and social data.
    const notice = document.createElement("div");
    notice.className = "demo-notice presentation-loading";
    notice.setAttribute("role", "status");
    let timer;
    document.addEventListener("click", event => {
        const link = event.target.closest("nav a[href], .teammates-hero a[href]");
        if (!link || link.origin !== location.origin || !/^\/(demo|sandbox|presentation)\//.test(link.pathname)
            || event.defaultPrevented || event.ctrlKey || event.shiftKey || event.metaKey || event.altKey
            || link.target || link.hash || document.querySelector("[data-team-editor]")) return;
        clearTimeout(timer);
        timer = setTimeout(() => {
            if (event.defaultPrevented) return;
            notice.textContent = link.pathname.startsWith("/sandbox/") ? "Preparing sandbox…" : "Loading demo data…";
            document.body.append(notice);
        }, 400);
    });
    addEventListener("pagehide", () => { clearTimeout(timer); notice.remove(); });
})();
