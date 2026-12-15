(() => {
    const dialog = document.querySelector("[data-listing-dialog]");
    if (dialog?.showModal) {
        const actionForm = dialog.querySelector("form");
        for (const link of document.querySelectorAll("[data-listing-confirm]")) {
            link.addEventListener("click", event => {
                if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                actionForm.action = link.href;
                dialog.querySelector("h2").textContent = link.textContent.trim();
                dialog.querySelector("[data-listing-explanation]").textContent = link.dataset.explanation;
                dialog.querySelector("[data-listing-submit]").textContent = link.textContent.trim();
                dialog.showModal();
                dialog.querySelector("[data-listing-cancel]").focus();
            });
        }
        dialog.querySelector("[data-listing-cancel]").addEventListener("click", () => dialog.close());
    }

    const form = document.querySelector("[data-team-editor]");
    if (!form) return;
    const find = name => form.querySelector(`[data-${name}]`);
    const field = name => form.elements.namedItem(name);
    const gameCatalog = JSON.parse(document.getElementById("teammate-editor-games").textContent);
    const previewDialog = document.getElementById("editor-game-dialog");
    const previewButton = find("editor-details");
    const gameContent = previewDialog.querySelector("[data-game-content]");
    const gameStatus = previewDialog.querySelector("[data-game-status]");
    const gameRetry = previewDialog.querySelector("[data-game-retry]");
    let previewRequest;

    async function showGame() {
        const selected = field("game_id").value;
        const game = gameCatalog[selected];
        if (!game) return;
        previewRequest?.abort();
        const request = new AbortController();
        previewRequest = request;
        gameContent.hidden = gameRetry.hidden = true;
        gameContent.replaceChildren();
        gameStatus.textContent = "Loading game details…";
        if (!previewDialog.open) previewDialog.showModal();
        previewDialog.querySelector("[data-game-close]").focus({preventScroll: true});
        try {
            const response = await fetch(game.details, {
                headers: {"X-Teammates-Fragment": "1"}, cache: "no-store", redirect: "error",
                signal: AbortSignal.any([request.signal, AbortSignal.timeout(12000)]),
            });
            if (!response.ok) throw new Error();
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            if (request !== previewRequest || !previewDialog.open) return;
            const overview = doc.querySelector("[data-game-preview]");
            if (overview?.dataset.gamePreview !== selected || overview.dataset.scope !== previewDialog.dataset.scope ||
                field("game_id").value !== selected) throw new Error();
            gameContent.append(overview);
            gameContent.hidden = false;
            gameContent.scrollTop = 0;
            gameStatus.textContent = "";
        } catch {
            if (request !== previewRequest) return;
            gameStatus.textContent = "Could not load game details. Check your connection or sign in again.";
            gameRetry.hidden = false;
        }
    }

    previewButton.addEventListener("click", showGame);
    gameRetry.addEventListener("click", showGame);
    previewDialog.querySelector("[data-game-close]").addEventListener("click", () => previewDialog.close());
    previewDialog.addEventListener("close", () => {
        previewRequest?.abort();
        previewRequest = null;
        gameContent.replaceChildren();
        previewButton.focus({preventScroll: true});
    });
    addEventListener("pagehide", () => previewDialog.close());
    const steps = [...form.querySelectorAll("[data-editor-step]")];
    const progress = document.querySelector("[data-editor-steps]");
    const countField = field("positions-TOTAL_FORMS");
    const rows = find("position-rows");
    const addButton = find("add-position");
    const submit = find("editor-submit");
    const submitLabel = submit.textContent;
    const error = find("editor-error");
    let invalidControl;
    const maximum = Number(form.dataset.maxSize);
    let activeStep = 0;
    let sending = false;

    const positionRows = () => [...rows.querySelectorAll("[data-position-row]")];
    const activeRows = () => positionRows().filter(row => !row.hidden);
    const roleField = row => row.querySelector("[data-role-select]");
    const placesField = row => row.querySelector("input[type=number]");
    const deleteField = row => row.querySelector("input[type=checkbox]");
    const selection = select => select.value ? select.selectedOptions[0].textContent : "";
    let original;
    let lastSize;
    let applyingSetup = false;
    function snapshot(saved) {
        const values = ["game_id", "title", "description", "objective", "owner_role", "mode", "playstyle", "community_id"]
            .map(name => (saved ? saved.fields[name] : field(name).value).replaceAll("\r\n", "\n"));
        const positions = saved ? saved.positions : activeRows().map(row => [roleField(row).value, placesField(row).value]);
        return JSON.stringify([values, positions.sort()]);
    }

    function warnBeforeLeaving(event) {
        if (sending || snapshot() === original) return;
        event.preventDefault();
        event.returnValue = true;
    }

    function clearError() {
        error.hidden = true;
        if (invalidControl) {
            invalidControl.removeAttribute("aria-invalid");
            invalidControl.removeAttribute("aria-errormessage");
            invalidControl = null;
        }
    }

    function showStep(index, focus) {
        activeStep = index;
        steps.forEach((section, step) => {
            section.hidden = step !== index;
            if (section.hidden) progress.children[step].removeAttribute("aria-current");
            else progress.children[step].setAttribute("aria-current", "step");
        });
        find("editor-back").hidden = index === 0;
        find("editor-next").hidden = index === steps.length - 1;
        submit.hidden = index !== steps.length - 1;
        clearError();
        find("editor-next").textContent = index === 0 ? "Next: Choose Your Goal" : "Next: Build Your Team";
        if (focus) steps[index].querySelector("h2").focus();
    }

    function showError(text, control) {
        clearError();
        error.textContent = text;
        if (control?.closest("details")) control.closest("details").open = true;
        const roleFinder = control?.matches("[data-role-select]") && control.closest("[data-role-picker]").querySelector("summary");
        invalidControl = roleFinder || control;
        invalidControl.setAttribute("aria-invalid", "true");
        invalidControl.setAttribute("aria-errormessage", error.id);
        const container = control.closest("[data-position-row]") || control.closest("[data-role-picker], .teammates-field") || control;
        container.after(error);
        error.hidden = false;
        invalidControl.focus();
        return false;
    }

    function validate(index) {
        const search = find("game-search");
        if (index === 0 && search && (!field("game_id").value || search.value.trim())) {
            showStep(0, false);
            return showError("Select a game from the search results.", find("game-search"));
        }
        for (const control of steps[index].querySelectorAll("input, textarea, select")) {
            if (!control.closest("[data-position-row]")?.hidden && !control.validity.valid) {
                showStep(index, false);
                return showError(control.validationMessage, control);
            }
        }
        if (index !== 2) return true;
        let total = 1;
        const chosen = new Set();
        for (const row of activeRows()) {
            const role = roleField(row);
            const places = placesField(row);
            const count = Number(places.value);
            if (!role.value) return showError("Choose a role for this row.", role);
            if (chosen.has(role.value)) return showError("Use one row per role. Change the number of places on that row.", role);
            if (!Number.isInteger(count) || count < 1) return showError("Enter at least one place for this role.", places);
            total += count;
            chosen.add(role.value);
        }
        if (total < 2) return showError("Add at least one teammate place.", addButton);
        if (total > maximum) return showError(`Keep the team to ${maximum} people, including the organizer.`, placesField(activeRows().at(-1)));
        return true;
    }

    function gameTile(tile, game) {
        if (!game?.cover) {
            tile.hidden = true;
            tile.removeAttribute("src");
            delete tile.dataset.cover;
        } else if (tile.dataset.cover !== game.cover) {
            tile.dataset.cover = game.cover;
            tile.hidden = false;
            tile.src = game.cover;
        }
    }

    function updatePreview() {
        const game = gameCatalog[field("game_id").value];
        const selectedGame = find("editor-game");
        selectedGame.hidden = !game;
        find("preview-empty").hidden = Boolean(game);
        find("team-preview").querySelector("article").hidden = !game;
        gameTile(selectedGame.querySelector("img"), game);
        find("editor-game-title").textContent = game?.title || "";
        find("editor-game-genre").textContent = [game?.year, game?.genre].filter(Boolean).join(" \u00b7 ");
        gameTile(find("preview-cover"), game);
        find("preview-game").textContent = game?.title || "Choose a game";
        find("preview-title").textContent = field("title").value.trim() || "Your team title";
        find("preview-goal").textContent = selection(field("objective"));
        find("preview-description").textContent = field("description").value.trim();
        find("preview-format").textContent = [selection(field("mode")), selection(field("playstyle"))].filter(Boolean).join(" · ");
        const list = find("preview-roles");
        list.replaceChildren();
        function showRole(role, placeText) {
            const item = document.createElement("li");
            const places = document.createElement("span");
            item.textContent = role;
            places.textContent = placeText;
            item.append(places);
            list.append(item);
        }
        showRole(selection(field("owner_role")), "Organizer");
        let size = 1;
        for (const row of activeRows()) {
            const role = selection(roleField(row));
            const count = Number(placesField(row).value);
            if (!role || !Number.isInteger(count) || count < 1) continue;
            size += count;
            showRole(role, count === 1 ? "1 place" : `${count} places`);
        }
        const sizeText = size === 1 ? "Organizer only" : `${size} people including the organizer`;
        const capacity = `Team size: ${sizeText} · Up to ${maximum} people`;
        if (find("team-size").textContent !== capacity) find("team-size").textContent = capacity;
        find("preview-size").textContent = sizeText;
        const sizeChanged = lastSize !== size && (lastSize !== undefined || field("revision").value);
        lastSize = size;
        if (sizeChanged && !applyingSetup) builder?.resize(size);
        addButton.disabled = size >= maximum || activeRows().length >= maximum - 1;
        if (snapshot() !== original) window.addEventListener("beforeunload", warnBeforeLeaving);
        else window.removeEventListener("beforeunload", warnBeforeLeaving);
    }

    function enableRow(row) {
        row.querySelector("[data-position-delete]").hidden = true;
        row.querySelector("[data-remove-position]").hidden = false;
        row.hidden = deleteField(row).checked;
    }

    addButton.hidden = false;
    for (const row of positionRows()) enableRow(row);
    function addRow() {
        let row = positionRows().find(item => item.hidden);
        if (row) {
            deleteField(row).checked = false;
            roleField(row).value = "";
            roleField(row).dispatchEvent(new Event("change", { bubbles: true }));
        } else {
            const index = Number(countField.value);
            if (index >= maximum - 1) return;
            const template = find("empty-position").innerHTML.replaceAll("__prefix__", String(index));
            rows.insertAdjacentHTML("beforeend", template);
            countField.value = String(index + 1);
            row = rows.lastElementChild;
            window.teammateRoles.setup(row);
            builder?.suggestRoles(row);
        }
        placesField(row).value = "1";
        enableRow(row);
        return row;
    }

    addButton.addEventListener("click", () => {
        const row = addRow();
        if (!row) return;
        clearError();
        updatePreview();
        row.querySelector("[data-role-finder] summary").focus();
    });
    rows.addEventListener("click", event => {
        const remove = event.target.closest("[data-remove-position]");
        if (!remove) return;
        clearError();
        const row = remove.closest("[data-position-row]");
        deleteField(row).checked = true;
        row.hidden = true;
        updatePreview();
        addButton.focus();
    });

    function titleSuggestions() {
        const panel = find("title-suggestions");
        const game = gameCatalog[field("game_id").value];
        const goal = field("objective");
        panel.querySelectorAll("button").forEach(button => button.remove());
        panel.hidden = !game || !goal.value;
        if (panel.hidden) return;
        const label = selection(goal);
        const title = field("title");
        for (const suffix of [label + " Crew", label + " Together"]) {
            const option = document.createElement("button");
            option.type = "button";
            option.className = "teammates-button teammates-button-secondary";
            option.textContent = game.title.slice(0, title.maxLength - suffix.length - 3) + " - " + suffix;
            option.addEventListener("click", () => {
                title.value = option.textContent;
                title.dispatchEvent(new Event("input", {bubbles: true}));
                title.focus();
            });
            panel.append(option);
        }
    }

    field("game_id").addEventListener("change", titleSuggestions);
    field("objective").addEventListener("change", titleSuggestions);
    titleSuggestions();

    form.noValidate = true;
    progress.hidden = false;
    find("team-preview").hidden = false;
    window.teammateRoles.setup(form);
    const builder = window.teammateBuilder?.setup(form, gameCatalog, applySetup);

    function applySetup(setup) {
        applyingSetup = true;
        for (const row of positionRows()) {
            deleteField(row).checked = true;
            row.hidden = true;
        }
        for (const [role, count] of Object.entries(setup.roles)) {
            const row = addRow();
            roleField(row).value = role;
            placesField(row).value = String(count);
            roleField(row).dispatchEvent(new Event("change", { bubbles: true }));
        }
        field("owner_role").value = setup.owner;
        field("owner_role").dispatchEvent(new Event("change", { bubbles: true }));
        field("playstyle").value = setup.playstyle;
        if (setup.mode) field("mode").value = setup.mode;
        updatePreview();
        applyingSetup = false;
    }
    for (const image of form.querySelectorAll("img")) image.addEventListener("error", () => { image.hidden = true; });
    const invalidStep = steps.findIndex(step => step.querySelector(".errorlist"));
    const firstStep = invalidStep >= 0 ? invalidStep : (find("editor-server-errors") ? steps.length - 1 : 0);
    showStep(firstStep, false);
    const saved = document.getElementById("teammate-saved-setup");
    original = snapshot(saved && JSON.parse(saved.textContent));
    updatePreview();
    form.addEventListener("input", updatePreview);
    form.addEventListener("change", updatePreview);
    form.addEventListener("input", clearError);
    form.addEventListener("change", clearError);
    find("editor-next").addEventListener("click", () => { if (validate(activeStep)) showStep(activeStep + 1, true); });
    find("editor-back").addEventListener("click", () => {
        if (activeStep > 0) showStep(activeStep - 1, true);
    });
    form.addEventListener("submit", event => {
        if (activeStep < steps.length - 1) {
            event.preventDefault();
            if (validate(activeStep)) showStep(activeStep + 1, true);
            return;
        }
        if (sending || !steps.every((_step, index) => validate(index))) {
            event.preventDefault();
            return;
        }
        sending = true;
        submit.disabled = true;
        submit.textContent = "Submitting…";
    });
    // The user already agreed to leave. Do not prompt again during session revalidation.
    addEventListener("pagehide", () => window.removeEventListener("beforeunload", warnBeforeLeaving));
    addEventListener("pageshow", () => {
        sending = false;
        submit.disabled = false;
        submit.textContent = submitLabel;
    });
})();
