(() => {
    const settings = document.querySelector("[data-compatibility-settings]");
    const panel = settings || document.querySelector("[data-compatibility-sharing]");
    if (!panel) return;

    let active;
    window.addEventListener("pagehide", () => {
        active?.abort();
        active = undefined;
        panel.hidden = true;
    });
    window.addEventListener("pageshow", event => {
        if (event.persisted) window.location.reload();
    });

    if (!settings) return;
    const form = settings.querySelector("form");
    const options = form.querySelector("fieldset");
    const button = form.querySelector("button");
    const status = form.querySelector("[data-sharing-status]");

    form.addEventListener("submit", async event => {
        event.preventDefault();
        if (active) return;
        const controller = new AbortController();
        const body = new FormData(form);
        active = controller;
        options.disabled = button.disabled = true;
        status.textContent = "Saving settings…";
        try {
            const response = await fetch(form.action, {
                method: "POST", body, credentials: "same-origin", cache: "no-store",
                headers: {"Accept": "application/json", "X-GameHub-Account": form.dataset.account},
                signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]),
            });
            if (active !== controller) return;
            const data = await response.json();
            if (active !== controller) return;
            if (!response.ok || response.redirected || data.mode !== body.get("mode")) {
                status.textContent = data.error || "Could not save your sharing settings.";
                return;
            }
            status.textContent = "Sharing settings saved.";
        } catch {
            if (active === controller) status.textContent = "Could not confirm the change. Reload your profile to check.";
        } finally {
            if (active === controller) {
                active = undefined;
                options.disabled = button.disabled = false;
            }
        }
    });
})();
