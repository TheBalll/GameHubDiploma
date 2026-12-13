(() => {
    const panel = document.querySelector("[data-profile-insights]");
    if (!panel) return;
    const message = panel.querySelector("[data-statistics-message]");
    let active;

    // Labels and exact counts are always present in the server-rendered text.
    function drawCharts() {
        for (const chart of panel.querySelectorAll("[data-chart]")) {
            const rows = [...chart.querySelectorAll("[data-value]")];
            // Genres can overlap, so only that chart scales to its largest bar.
            const maximum = Number(chart.dataset.total) || Math.max(1, ...rows.map(row => Number(row.dataset.value)));
            for (const row of rows) {
                const bar = document.createElement("span");
                bar.className = "insight-bar";
                bar.setAttribute("aria-hidden", "true");
                bar.style.setProperty("--share", (100 * Number(row.dataset.value) / maximum) + "%");
                row.after(bar);
            }
        }
    }

    async function refresh() {
        active?.abort();
        const controller = new AbortController();
        active = controller;
        const timer = setTimeout(() => controller.abort(), 10000);
        const current = panel.querySelector("[data-statistics]");
        current.setAttribute("aria-busy", "true");
        try {
            const response = await fetch("?fragment=statistics", {
                signal: controller.signal, cache: "no-store",
                headers: { "X-GameHub-Account": panel.dataset.account },
            });
            if (active !== controller) return;
            if (response.redirected || [401, 403].includes(response.status)) {
                document.documentElement.style.display = "none";
                location.reload();
                return;
            }
            if (!response.ok) throw new Error();
            const fragment = new DOMParser().parseFromString(await response.text(), "text/html");
            const updated = fragment.querySelector("[data-statistics]");
            if (!updated) throw new Error();
            if (active !== controller) return;
            const summary = current.querySelector("summary");
            const distribution = updated.querySelector("details");
            if (distribution) distribution.open = Boolean(current.querySelector("details")?.open);
            const focused = document.activeElement === summary;
            current.replaceWith(updated);
            drawCharts();
            if (focused) updated.querySelector("summary")?.focus({preventScroll: true});
            message.textContent = "Your stats are up to date.";
        } catch {
            if (active === controller) message.textContent = "Could not update your stats. Reload to try again.";
        } finally {
            clearTimeout(timer);
            if (active === controller) {
                current.removeAttribute("aria-busy");
                active = null;
            }
        }
    }

    drawCharts();
    document.addEventListener("gamehub:steam-library-changed", refresh);
    addEventListener("pagehide", event => {
        active?.abort();
        active = null;
        if (event.persisted) document.documentElement.style.display = "none";
    });
    addEventListener("pageshow", event => {
        if (event.persisted) location.reload();
    });
})();
