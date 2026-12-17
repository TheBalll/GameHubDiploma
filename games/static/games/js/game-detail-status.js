const statusForm = document.getElementById("detailLibraryStatus");
if (statusForm) {
    const statusSelect = document.getElementById("detailLibrarySelect");
    const statusMessage = document.getElementById("detailLibraryStatusMessage");
    const saveStatus = statusForm.querySelector('button[type="submit"]');
    statusForm.addEventListener("submit", async event => {
        event.preventDefault();
        if (saveStatus.disabled || !statusSelect.value) return;

        const body = new FormData(statusForm);
        saveStatus.disabled = true;
        statusSelect.disabled = true;
        statusMessage.hidden = true;
        try {
            const response = await fetch(statusForm.action, {
                method: "POST",
                credentials: "same-origin",
                body,
                headers: {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"},
                signal: AbortSignal.timeout(15000),
            });
            if (response.redirected) {
                const destination = new URL(response.url);
                if (destination.origin === location.origin) location.assign(destination.href);
                return;
            }
            const result = await response.json();
            if (!response.ok || !result.success || result.status !== body.get("status")) {
                throw new Error("Status was not confirmed");
            }
            statusSelect.value = result.status;
            statusMessage.textContent = "Library status saved.";
        } catch {
            statusMessage.textContent = "Could not confirm your library status. Reload the page or try again.";
        } finally {
            statusMessage.hidden = false;
            statusSelect.disabled = false;
            saveStatus.disabled = false;
        }
    });
}
