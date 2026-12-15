(() => {
    const form = document.getElementById("team-fit");
    if (!form) return;
    const output = form.querySelector("[data-fit-output]");
    const scope = document.querySelector("[data-team-back]").dataset.scope;
    let active;
    let timer;

    function cancel() {
        clearTimeout(timer);
        active?.abort();
        active = null;
    }

    async function compare() {
        cancel();
        const controller = new AbortController();
        active = controller;
        const answers = new FormData(form);
        answers.set("compare", "1");
        output.textContent = "Checking preferences…";
        try {
            const response = await fetch(form.action, {
                method: "POST", body: answers, cache: "no-store",
                signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
            });
            if (active !== controller) return;
            const url = new URL(response.url);
            if ([401, 403, 404].includes(response.status) || url.pathname === "/login/") {
                location.reload();
                return;
            }
            if (!response.ok || !response.redirected || url.origin !== location.origin ||
                url.pathname !== location.pathname) throw new Error();
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            if (active !== controller) return;
            if (doc.querySelector("[data-team-back]")?.dataset.scope !== scope) {
                location.reload();
                return;
            }
            const result = doc.querySelector(".teammates-fit-result");
            const composition = doc.querySelector(".teammates-composition");
            if (!result || !composition) throw new Error();
            output.replaceChildren(result);
            form.querySelector("[data-fit-clear]").hidden = false;
            const current = document.querySelector(".teammates-composition");
            for (const card of current.querySelectorAll("[data-team-role]")) {
                const updated = composition.querySelector('[data-team-role="' + card.dataset.teamRole + '"]');
                card.removeAttribute("data-preferred");
                card.querySelector(".teammates-preferred")?.remove();
                const indicator = updated?.querySelector(".teammates-preferred");
                if (indicator) {
                    card.setAttribute("data-preferred", "");
                    card.querySelector("h3").after(indicator);
                }
            }
            history.replaceState(history.state, "", url.pathname + url.search + "#team-fit");
        } catch {
            if (active === controller) output.textContent = "Could not compare. Select Check fit to retry.";
        }
    }

    form.addEventListener("change", event => {
        if (!event.target.name.startsWith("fit-")) return;
        cancel();
        output.textContent = "Checking preferences…";
        timer = setTimeout(compare, 250);
    });
    form.addEventListener("submit", event => { event.preventDefault(); compare(); });
    addEventListener("pagehide", cancel);
})();
