(() => {
    function configure(form) {
        const {kind, description, scheduled_at: date, title, age_category, supervision} = form.elements;
        const publish = form.querySelector('[value="create_event"]');
        const originalLimit = description.maxLength;
        function update() {
            const challenge = kind.value === "challenge";
            const venue = form.querySelector("[data-venue]");
            if (venue) {
                venue.hidden = challenge;
                const {city, venue_type: place} = form.elements;
                city.disabled = place.disabled = challenge;
                const facilitated = !challenge && Boolean(city.value || place.value);
                if (facilitated) supervision.value = "facilitated_demo";
                supervision.disabled = facilitated;
            }
            title.placeholder = challenge ? "Starter gear challenge" : "Co-op game night";
            date.labels[0].textContent = challenge ? "Deadline" : "Date & time";
            description.labels[0].textContent = challenge ? "Goal · up to 200 characters" : "Description";
            description.placeholder = challenge ? "What should players achieve?" : "What will you do together?";
            if (challenge) description.maxLength = 200;
            else if (originalLimit >= 0) description.maxLength = originalLimit;
            else description.removeAttribute("maxlength");
            description.setCustomValidity(challenge && description.value.length > 200
                ? "Shorten your goal to 200 characters." : "");
            publish.textContent = challenge ? "Publish challenge" : "Publish event";
            form.querySelector("[data-settings]").textContent =
                [age_category, supervision].map(select => select.selectedOptions[0]?.text).join(" · ");
        }
        form.addEventListener("change", update);
        description.addEventListener("input", update);
        form.addEventListener("invalid", event => {
            const options = event.target.closest(".ge-options");
            if (options) options.open = true;
        }, true);
        window.addEventListener("pageshow", update);
        update();
    }
    document.querySelectorAll(".ge-create form").forEach(configure);
    document.addEventListener("click", event => {
        if (event.target.closest(".ld-invite [data-launch]")) {
            document.getElementById("lead-modal").showModal();
        }
        if (event.target.closest("#lead-modal [data-close]")) {
            document.getElementById("lead-modal").close();
        }
    });
})();
