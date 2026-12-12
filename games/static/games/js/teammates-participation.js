(() => {
    const panel = document.querySelector(".teammates-module");
    for (const image of panel.querySelectorAll("[data-team-art]")) {
        image.addEventListener("error", () => { image.hidden = true; });
        if (image.complete && !image.naturalWidth) image.hidden = true;
    }
    window.teammateRoles?.setup(panel);
    const role = panel.querySelector("#team-request-role");
    for (const button of panel.querySelectorAll("[data-choose-role]")) {
        button.hidden = false;
        button.addEventListener("click", () => {
            role.value = button.dataset.chooseRole;
            role.focus();
            role.form.scrollIntoView({ block: "center" });
        });
    }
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
