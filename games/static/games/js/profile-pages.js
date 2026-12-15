(() => {
    const owner = document.querySelector("[data-profile-insights]");
    if (!owner) return;
    const sections = [
        {id: "recent-activity", key: "activity_page", fragment: "activity"},
        {id: "my-reviews", key: "review_page", fragment: "reviews"},
    ];
    let current = new URL(location.href);
    let active;
    const status = document.createElement("span");
    status.setAttribute("role", "status");

    function syncLinks() {
        for (const {id, key} of sections) {
            for (const link of document.querySelectorAll("#" + id + " .insight-pages a")) {
                const url = new URL(link.href);
                for (const other of sections) {
                    if (other.key !== key) url.searchParams.set(other.key, current.searchParams.get(other.key) || "1");
                }
                link.href = url.href;
            }
        }
    }

    async function show(url, push) {
        active?.abort();
        const controller = new AbortController();
        active = controller;
        const changes = sections.filter(({key}) =>
            (url.searchParams.get(key) || "1") !== (current.searchParams.get(key) || "1"));
        status.remove();
        if (!changes.length) return;
        const panel = document.getElementById(changes[0].id);
        panel.querySelector(".insight-pages")?.append(status);
        status.textContent = "Loading…";
        const timer = setTimeout(() => controller.abort(), 12000);
        try {
            const panels = await Promise.all(changes.map(async ({id, fragment}) => {
                const endpoint = new URL(url);
                endpoint.searchParams.set("fragment", fragment);
                const response = await fetch(endpoint, {signal: controller.signal, cache: "no-store",
                    headers: {"X-GameHub-Account": owner.dataset.account}});
                if (active !== controller) return;
                if (response.redirected || [401, 403].includes(response.status)) {
                    document.documentElement.style.display = "none";
                    location.reload();
                    return;
                }
                if (!response.ok) throw new Error();
                const section = new DOMParser().parseFromString(await response.text(), "text/html").getElementById(id);
                if (!section) throw new Error();
                return section;
            }));
            if (active !== controller || panels.some(item => !item)) return;
            const y = scrollY;
            const focused = panel.contains(document.activeElement);
            for (const section of panels) document.getElementById(section.id).replaceWith(section);
            current = url;
            if (push) history.pushState(null, "", url);
            syncLinks();
            if (focused) {
                panels[0].tabIndex = -1;
                panels[0].focus({preventScroll: true});
            }
            window.scrollTo({top: y, behavior: "instant"});
        } catch {
            if (active !== controller) return;
            status.textContent = "Could not load this page. ";
            const retry = document.createElement("button");
            retry.type = "button";
            retry.textContent = "Try again";
            retry.onclick = () => show(url, push);
            status.append(retry);
        } finally {
            clearTimeout(timer);
        }
    }

    document.addEventListener("click", event => {
        const link = event.target.closest("#recent-activity .insight-pages a, #my-reviews .insight-pages a");
        if (!link || event.defaultPrevented || event.button || event.ctrlKey || event.shiftKey || event.altKey || event.metaKey) return;
        event.preventDefault();
        const url = new URL(link.href);
        url.hash = "";
        show(url, true);
    });
    addEventListener("popstate", () => show(new URL(location.href), false));
    addEventListener("pagehide", () => { active?.abort(); active = null; });
})();
