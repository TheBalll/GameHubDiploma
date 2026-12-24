(() => {
    const filters = document.querySelector?.(".activity-filters");
    if (filters) {
        const city = filters.elements.city;
        const syncCity = () => {
            city.disabled = filters.elements.format.value === "online";
            if (city.disabled) city.value = "";
        };
        filters.elements.format.addEventListener("change", syncCity);
        window.addEventListener("pageshow", syncCity);
        syncCity();
    }

    let refreshVersion = 0;
    async function refreshActivities(panel, status) {
        const version = ++refreshVersion;
        try {
            const response = await fetch(location.href, {mode:"same-origin", cache:"no-store", redirect:"error"});
            if (!response.ok) throw new Error();
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            const fresh = doc.querySelector("[data-home-activities]");
            if (!fresh || fresh.dataset.homeActivities !== panel.dataset.homeActivities) throw new Error();
            if (version === refreshVersion && !panel.querySelector("button:disabled")) {
                panel.replaceWith(fresh);
            }
        } catch {
            status.textContent += " · Refresh to update schedule.";
        }
    }

    document.addEventListener("submit", async event => {
        const form = event.target;
        if (!form.matches(".activity-choice")) return;
        event.preventDefault();
        const button = form.querySelector("button");
        if (button.disabled) return;
        const status = form.querySelector("[role=status]");
        const data = new FormData(form);
        data.set("action", button.value);
        status.textContent = "Saving…";
        button.disabled = true;
        try {
            const response = await fetch(form.getAttribute("action"), {
                method: "POST", body: data, mode: "same-origin", redirect: "error",
                headers: {"X-Discussion-Owner": form.dataset.owner}
            });
            if (!response.ok) {
                status.textContent = [403, 404, 409].includes(response.status)
                    ? "This activity changed or is unavailable. Refresh to check."
                    : "Couldn't save. Try again.";
                return;
            }
            const {participating} = await response.json();
            if (typeof participating !== "boolean") throw new Error("Missing activity state");
            button.value = participating ? "leave_activity" : "join_activity";
            button.textContent = (participating ? "Leave " : "Join ") + button.dataset.type;
            status.textContent = participating ? "Joined" : "Left";
            const panel = form.closest("[data-home-activities]");
            if (panel) {
                button.disabled = false;
                await refreshActivities(panel, status);
            } else if (!participating && form.closest(".event-row") && document.querySelector('.activity-filters input[name="joined"]')) {
                location.reload();
            }
        } catch {
            status.textContent = "Save not confirmed. Refresh to check.";
        } finally {
            button.disabled = false;
        }
    });
    window.addEventListener("pageshow", event => {
        if (event.persisted && document.querySelector(".activity-choice")) location.reload();
    });
})();
