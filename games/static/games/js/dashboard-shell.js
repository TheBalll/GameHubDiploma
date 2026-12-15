(() => {
    const root = document.documentElement;
    const key = "gamehub.sidebar.collapsed";
    try {
        if (localStorage.getItem(key) === "true") root.dataset.sidebar = "collapsed";
    } catch {
        // The sidebar still works when storage is disabled.
    }

    document.addEventListener("DOMContentLoaded", () => {
        const toggle = document.querySelector("[data-sidebar-toggle]");
        if (toggle) {
            const labelToggle = () => {
                const collapsed = root.dataset.sidebar === "collapsed";
                const label = collapsed ? "Expand sidebar" : "Collapse sidebar";
                toggle.setAttribute("aria-expanded", String(!collapsed));
                toggle.setAttribute("aria-label", label);
                toggle.title = label;
            };
            toggle.addEventListener("click", () => {
                const collapse = root.dataset.sidebar !== "collapsed";
                root.dataset.sidebar = collapse ? "collapsed" : "expanded";
                labelToggle();
                try {
                    localStorage.setItem(key, String(collapse));
                } catch {
                    // This page retains the current choice.
                }
            });
            labelToggle();
            toggle.hidden = false;
        }

        const account = document.getElementById("profileDropdown");
        const button = document.getElementById("profileDropdownButton");
        const menu = document.getElementById("profileDropdownMenu");
        if (!account || !button || !menu) return;

        function setOpen(open) {
            menu.hidden = !open;
            button.setAttribute("aria-expanded", String(open));
        }
        button.addEventListener("click", () => setOpen(menu.hidden));
        document.addEventListener("click", event => {
            if (!account.contains(event.target)) setOpen(false);
        });
        account.addEventListener("focusout", event => {
            if (event.relatedTarget && !account.contains(event.relatedTarget)) setOpen(false);
        });
        account.addEventListener("keydown", event => {
            if (event.key !== "Escape" || menu.hidden) return;
            setOpen(false);
            button.focus();
        });
    });
})();
