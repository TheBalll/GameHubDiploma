document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("addToLibraryForm");
    const button = document.getElementById("addToLibraryButton");
    const message = document.getElementById("addToLibraryMessage");
    if (!form || !button || !message) return;

    const {statusUrl} = form.dataset;
    const refresh = document.getElementById("libraryAddRefreshLink");
    const signIn = document.getElementById("libraryAddSignInLink");
    const headers = {"Accept": "application/json", "X-Requested-With": "XMLHttpRequest"};
    let needsVerification = false;
    let blocked = false;
    let retryAt = 0;

    function show(text) {
        message.textContent = text;
        message.hidden = false;
    }

    function requireNewLink(link, text) {
        show(text);
        link.hidden = false;
        button.textContent = "Add to Library";
        blocked = true;
    }

    function navigate(url, replace = false) {
        if (typeof url !== "string" || !url) return false;
        const page = new URL(window.location.href);
        const destination = new URL(url, page);
        if (destination.origin !== page.origin) return false;
        if (replace) window.location.replace(destination.href);
        else window.location.assign(destination.href);
        blocked = true;
        return true;
    }

    function unlockWhenReady() {
        const remaining = retryAt - Date.now();
        if (remaining > 0) setTimeout(unlockWhenReady, Math.min(remaining, 2147483647));
        else if (!blocked) button.disabled = false;
    }

    function showRetry(response, text) {
        const value = response.headers.get("Retry-After");
        const now = Date.now();
        const deadline = /^\d+$/.test(value) ? now + Number(value) * 1000 : Date.parse(value);
        if (Number.isFinite(deadline) && deadline > now) {
            retryAt = deadline;
            const seconds = Math.ceil((deadline - now) / 1000);
            const wait = seconds >= 60
                ? new Intl.NumberFormat("en", {style: "unit", unit: "minute", unitDisplay: "long"}).format(Math.ceil(seconds / 60))
                : new Intl.NumberFormat("en", {style: "unit", unit: "second", unitDisplay: "long"}).format(seconds);
            show(`${text} Retry available in ${wait}.`);
            unlockWhenReady();
        } else {
            show(text);
        }
    }

    async function checkSaved() {
        const unavailable = "Could not verify the result. Try again to check your library before adding.";
        try {
            const response = await fetch(statusUrl, {
                headers, credentials: "same-origin", signal: AbortSignal.timeout(10000),
            });
            if (response.redirected || response.status === 401) {
                requireNewLink(signIn, "Your session ended. Sign in again to check your library.");
                return false;
            }
            if (response.status === 403) {
                requireNewLink(refresh, "This recommendation link expired or is no longer available.");
                return false;
            }
            if (response.status === 503) {
                showRetry(response, unavailable);
                return false;
            }
            if (!response.ok) throw new Error("Library status unavailable");
            const result = await response.json();
            if (result?.saved === true && navigate(result.details_url, true)) return false;
            if (result?.saved !== false) throw new Error("Invalid library status");
            needsVerification = false;
            return true;
        } catch {
            show(unavailable);
            return false;
        }
    }

    form.addEventListener("submit", async event => {
        event.preventDefault();
        if (button.disabled || retryAt > Date.now()) return;

        button.disabled = true;
        button.textContent = "Adding...";
        message.hidden = true;

        try {
            if (needsVerification && !await checkSaved()) return;
            const response = await fetch(form.action, {
                method: "POST", credentials: "same-origin", body: new FormData(form),
                headers, signal: AbortSignal.timeout(35000),
            });
            if (statusUrl && (response.status === 401 || response.redirected)) {
                requireNewLink(signIn, "Your session ended. Sign in again to add this game.");
                return;
            }
            if (response.redirected && navigate(response.url)) return;
            const result = await response.json().catch(() => null);
            if (response.ok && result?.success === true) {
                if (statusUrl) {
                    if (!navigate(result.details_url, true)) throw new Error("Missing game details URL");
                    return;
                }
                blocked = true;
                button.textContent = "Added to Library";
                button.classList.add("added");
                show(result.message);
                return;
            }
            if (statusUrl && response.status === 403 && result?.code === "token_expired") {
                requireNewLink(refresh, "This recommendation expired. Refresh your recommendations and open the game again.");
            } else if (statusUrl && response.status === 403 && result?.code === "token_invalid") {
                requireNewLink(refresh, "This recommendation is unavailable. Refresh your recommendations to try again.");
            } else if (statusUrl && response.status === 403) {
                show("This request could not be verified. Reload the page before trying again.");
            } else if (response.status === 503 && typeof result?.error === "string"
                && (!statusUrl || ["library_busy", "provider_unavailable"].includes(result.code))) {
                showRetry(response, result.error);
            } else if (response.status >= 400 && response.status < 500) {
                show(result?.error || "Unable to add this game. Refresh the page before trying again.");
            } else {
                throw new Error("Unconfirmed library change");
            }
        } catch {
            if (statusUrl) {
                needsVerification = true;
                if (await checkSaved()) show("This game is not in your library yet. You can try adding it again.");
            } else {
                show("Unable to add game. Please try again.");
            }
        } finally {
            if (!blocked) {
                button.textContent = "Add to Library";
                button.disabled = retryAt > Date.now();
            }
        }
    });
});
