document.querySelectorAll("[data-layout-choice]").forEach(control => {
    const grid = document.getElementById(control.dataset.layoutTarget);
    if (!grid) return;

    const key = "gamehub.layout." + control.dataset.layoutChoice;
    const buttons = Array.from(control.querySelectorAll("button"));
    let layout = "grid";
    try {
        if (localStorage.getItem(key) === "list") layout = "list";
    } catch {
        // The layout can still be changed for this page.
    }

    function showLayout(value) {
        grid.dataset.layout = value;
        buttons.forEach(button => button.setAttribute("aria-pressed", String(button.value === value)));
    }

    buttons.forEach(button => button.addEventListener("click", () => {
        showLayout(button.value);
        try {
            localStorage.setItem(key, button.value);
        } catch {
            // The current layout is already active.
        }
    }));
    showLayout(layout);
    control.hidden = false;
});
