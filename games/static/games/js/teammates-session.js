// A history snapshot can outlive the server session even with Cache-Control: no-store.
(() => {
    const fromPost = document.currentScript.hasAttribute("data-from-post");

    addEventListener("pagehide", event => {
        if (event.persisted) document.documentElement.style.display = "none";
    });
    addEventListener("pageshow", event => {
        if (!event.persisted) return;
        // Recheck access before showing anything. Never resubmit a previous form.
        if (fromPost) location.replace(location.pathname + location.search);
        else location.reload();
    });
})();
