(() => {
    function recover(img) {
        const cover = img.dataset.cover;
        if (cover && cover !== img.getAttribute("src")) {
            delete img.dataset.cover;
            img.src = cover;
        } else {
            img.hidden = true;
        }
    }

    document.addEventListener("error", event => {
        if (event.target.matches?.(".gh-group-art img[data-group-art]")) recover(event.target);
    }, true);
    document.querySelectorAll(".gh-group-art img[data-group-art]").forEach(img => {
        if (img.complete && !img.naturalWidth) recover(img);
    });

    const frame = document.querySelector(".gh-banner-frame");
    if (!frame) return;
    const original = frame.querySelector("img[data-group-art]");
    const tried = new Set();

    async function tryBanner(url) {
        if (!url || tried.has(url)) return false;
        tried.add(url);
        const img = new Image();
        img.referrerPolicy = "no-referrer";
        img.alt = "";
        img.dataset.groupArt = "";
        img.src = url;
        try { await img.decode(); } catch { return false; }
        if (img.naturalWidth < img.naturalHeight * 1.45) return false;
        frame.classList.remove("composed");
        frame.querySelector("img")?.remove();
        frame.prepend(img);
        return true;
    }

    async function resolve() {
        if (original) {
            tried.add(original.src);
            try {
                await original.decode();
                if (original.naturalWidth >= original.naturalHeight * 1.45) return;
                frame.classList.add("composed");
            } catch {
                original.hidden = true;
                if (original.dataset.cover) {
                    original.src = original.dataset.cover;
                    try {
                        await original.decode();
                        original.hidden = false;
                        if (original.naturalWidth >= original.naturalHeight * 1.45) return;
                        frame.classList.add("composed");
                    } catch { original.hidden = true; }
                }
            }
        }
        if (!frame.dataset.artUrl) return;
        try {
            const response = await fetch(frame.dataset.artUrl, {mode: "same-origin", redirect: "error"});
            if (!response.ok) return;
            const {steam, art} = await response.json();
            if (Number.isSafeInteger(steam) && steam > 0 &&
                await tryBanner("https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/" + steam + "/header.jpg")) return;
            if (typeof art === "string" && /^[a-zA-Z0-9_-]+$/.test(art)) {
                await tryBanner("https://images.igdb.com/igdb/image/upload/t_720p/" + art + ".jpg");
            }
        } catch { /* Keep the local artwork when offline. */ }
    }
    resolve();
})();
