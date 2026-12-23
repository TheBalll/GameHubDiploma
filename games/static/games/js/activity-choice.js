(() => {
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
            if (!participating && form.closest(".event-row") && document.querySelector('.activity-filters input[name="joined"]')) {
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
