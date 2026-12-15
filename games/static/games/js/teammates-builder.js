(() => {
    function setup(form, catalog, applySetup) {
        const { templates, occupied, goal_templates, style_templates } =
            JSON.parse(document.getElementById("teammate-builder-data").textContent);
        const roles = JSON.parse(document.getElementById("teammate-role-data").textContent);
        const dialog = document.querySelector("[data-setup-dialog]");
        if (!dialog?.showModal) return;
        const field = name => form.elements.namedItem(name);
        const find = name => document.querySelector(`[data-${name}]`);
        const label = (name, value) => [...field(name).options].find(option => option.value === value).textContent;
        const hint = find("goal-hint");
        const status = find("setup-status");
        const review = find("review-setup");
        const practice = form.hasAttribute("data-practice");
        let suggestion;
        let requestedSize;

        function suggestRoles(root) {
            if (!suggestion) return;
            const choices = new Set([suggestion.owner, ...Object.keys(suggestion.roles)]);
            window.teammateRoles.suggest(root, choices);
        }

        function update() {
            const game = catalog[field("game_id").value];
            const objective = field("objective").value;
            const selectedStyle = field("playstyle").value;
            const supported = game?.templates;
            const templateKey = supported ? [
                ...(goal_templates[objective] || []), ...(style_templates[selectedStyle] || []), ...supported,
            ].find(key => supported.includes(key)) : game?.template;
            const template = templates[templateKey];
            const variant = template?.variants[objective];
            hint.hidden = !template;
            if (template) hint.textContent = "Suggested demo goal · " + label("objective", template.goal);
            find("builder").hidden = !variant;
            status.textContent = "";
            if (!variant) {
                suggestion = undefined;
                return;
            }

            const places = practice && requestedSize ? resize(variant.roles, requestedSize) : { ...variant.roles };
            for (const [role, count] of Object.entries(occupied)) {
                places[role] = Math.max(places[role] || 0, count);
            }
            const size = 1 + Object.values(places).reduce((sum, count) => sum + count, 0);
            const currentMode = field("mode").value;
            const mode = practice && game.modes.includes(currentMode) ? currentMode :
                practice && selectedStyle === "cooperative" && game.modes.includes("co_op") ? "co_op" : game.modes[0];
            const playstyle = practice ? selectedStyle : variant.playstyle;
            suggestion = { owner: template.owner, roles: places, playstyle, mode };
            suggestRoles(form);
            const goal = label("objective", objective);
            const style = label("playstyle", playstyle);
            const summary = [game.title, goal, ...(style === goal ? [] : [style]), size + " people"].join(" · ");
            const lineup = ["Organizer · " + roles[template.owner][0],
                ...Object.entries(places).map(([role, count]) => roles[role][0] + " × " + count)].join("  /  ");
            find("template-source").textContent = templateKey === "general"
                ? "General team setup. The catalog has no specific category for a suggested lineup."
                : template.label + " demo template";
            find("template-summary").textContent = summary;
            find("template-roles").textContent = lineup;
            find("template-mode").textContent = mode ? "Suggested session · " + label("mode", mode)
                : "No verified team mode. Your chosen format is a practice scenario.";
            find("setup-description").textContent = summary + ". " + lineup;
            find("setup-mode").textContent = mode ? "The session type will change to " + label("mode", mode) + "."
                : "Your session type stays the same.";
            review.disabled = size > Number(form.dataset.maxSize);
            if (review.disabled) status.textContent = "This suggestion would exceed the team limit with occupied places. Adjust the roles manually.";
            else if (Object.keys(occupied).length) status.textContent = "The suggestion keeps all occupied teammate places.";
        }

        function resize(defaults, size) {
            const pattern = [];
            const roles = Object.entries(defaults);
            for (let i = 0; i < Math.max(...Object.values(defaults)); i++) {
                for (const [role, count] of roles) {
                    if (i < count) pattern.push(role);
                }
            }
            const result = {};
            for (let i = 0; i < size - 1; i++) {
                const role = pattern[i % pattern.length];
                result[role] = (result[role] || 0) + 1;
            }
            return result;
        }

        review.addEventListener("click", () => {
            dialog.showModal();
            find("keep-setup").focus();
        });
        find("keep-setup").addEventListener("click", () => dialog.close());
        find("apply-setup").addEventListener("click", () => {
            applySetup(suggestion);
            dialog.close();
            status.textContent = "Suggestion applied. You can still edit the roles and places.";
        });
        field("game_id").addEventListener("change", update);
        field("objective").addEventListener("change", update);
        if (practice) {
            field("playstyle").addEventListener("change", update);
            field("mode").addEventListener("change", update);
        }
        update();
        return {
            suggestRoles,
            resize(size) {
                if (!practice || size < 2 || size > Number(form.dataset.maxSize) || size === requestedSize) return;
                requestedSize = size;
                update();
            },
        };
    }

    window.teammateBuilder = { setup };
})();
