(() => {
    const panel = document.querySelector(".teammates-module");
    for (const form of panel.querySelectorAll("[data-participation-form]")) {
        form.addEventListener("submit", event => {
            if (form.getAttribute("aria-busy") === "true") {
                event.preventDefault();
                return;
            }
            form.setAttribute("aria-busy", "true");
            if (event.submitter) {
                event.submitter.textContent = "Submitting…";
                event.submitter.disabled = true;
            }
        });
    }
    addEventListener("pagehide", event => {
        if (event.persisted) panel.hidden = true;
    });
    addEventListener("pageshow", event => {
        if (event.persisted) location.reload();
    });
})();
