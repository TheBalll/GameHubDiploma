(() => {
    const data = document.getElementById("teammate-role-data");
    if (!data) return;
    const roles = JSON.parse(data.textContent);
    const initialized = new WeakSet();

    function roleButton(id, label) {
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.pickRole = id;
        button.textContent = label;
        return button;
    }

    function suggest(root, choices) {
        for (const widget of root.querySelectorAll("[data-role-picker]")) {
            widget.querySelector("[data-role-summary]").textContent = "Suggested roles for this demo setup";
            const buttons = widget.querySelector("[data-role-suggestions]");
            const selected = widget.querySelector("[data-role-select]").value;
            buttons.replaceChildren();
            for (const id of choices) {
                const button = roleButton(id, roles[id][0]);
                button.setAttribute("aria-pressed", String(selected === id));
                buttons.append(button);
            }
        }
    }

    function setup(root) {
        for (const widget of root.querySelectorAll("[data-role-picker]")) {
            if (initialized.has(widget)) continue;
            initialized.add(widget);
            const finder = widget.querySelector("[data-role-finder]");
            const select = widget.querySelector("[data-role-select]");
            const search = finder.querySelector("[data-role-search]");
            const category = finder.querySelector("[data-picker-category]");
            const suggestions = finder.querySelector("[data-role-suggestions]");
            const results = finder.querySelector("[data-role-results]");
            const description = finder.querySelector("[data-role-description]");
            const all = finder.querySelector("[data-all-roles]");
            const selected = widget.querySelector("[data-selected-role]");
            const clear = widget.querySelector("[data-clear-role]");
            let showAll = false;

            function indicateRole() {
                for (const button of finder.querySelectorAll("[data-pick-role]")) {
                    button.setAttribute("aria-pressed", String(Boolean(select.value) && button.dataset.pickRole === select.value));
                }
                description.textContent = roles[select.value]?.[1] || "";
                description.hidden = !description.textContent;
                const label = select.value ? select.selectedOptions[0].textContent : select.options[0].textContent;
                if (selected.textContent !== label) selected.textContent = label;
                if (clear) {
                    clear.hidden = !select.value;
                    clear.setAttribute("aria-label", "Clear role: " + label);
                }
            }

            function updateList() {
                const term = search.value.trim().toLowerCase();
                const filtered = Boolean(term || category.value);
                results.hidden = !showAll && !filtered;
                suggestions.hidden = filtered;
                finder.querySelector("[data-role-summary]").hidden = filtered;
                all.setAttribute("aria-expanded", String(!results.hidden));
                all.textContent = filtered ? "All roles" : showAll ? "Hide all roles" : "All roles";
                results.replaceChildren();
                if (!results.hidden) {
                    for (const option of select.options) {
                        const definition = roles[option.value];
                        if (!definition || (category.value && !definition[2].includes(category.value))) continue;
                        if (!`${option.text} ${definition[1]}`.toLowerCase().includes(term)) continue;
                        results.append(roleButton(option.value, option.text));
                    }
                    if (!results.children.length) results.textContent = "No roles found. Try a different name or category.";
                }
                indicateRole();
            }

            finder.hidden = false;
            widget.querySelector("[data-role-native]").hidden = true;
            widget.querySelector("[data-role-selection]").hidden = false;
            select.addEventListener("change", indicateRole);
            search.addEventListener("input", updateList);
            search.addEventListener("keydown", event => {
                if (event.key === "Enter") event.preventDefault();
            });
            category.addEventListener("change", updateList);
            all.addEventListener("click", () => {
                showAll = results.hidden || Boolean(search.value || category.value);
                search.value = "";
                category.value = "";
                updateList();
            });
            widget.addEventListener("click", event => {
                const button = event.target.closest("[data-pick-role], [data-clear-role]");
                if (!button) return;
                select.value = button.dataset.pickRole || "";
                if (button === clear) finder.querySelector("summary").focus({ preventScroll: true });
                select.dispatchEvent(new Event("change", { bubbles: true }));
            });
            finder.addEventListener("keydown", event => {
                if (event.key === "Escape" && finder.open) {
                    event.preventDefault();
                    finder.open = false;
                    finder.querySelector("summary").focus();
                } else if (event.key === "ArrowDown" && event.target === search && !results.hidden) {
                    event.preventDefault();
                    results.querySelector("button")?.focus();
                }
            });
            indicateRole();
        }
    }

    window.teammateRoles = { setup, suggest };
})();
