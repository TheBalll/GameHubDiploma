(() => {
    function configure(form) {
        const {kind, challenge_goal: goal, scheduled_at: date} = form.elements;
        function update() {
            const challenge = kind.value === "challenge";
            goal.required = challenge;
            goal.disabled = !challenge;
            const wrapper = goal.closest(".ld-challenge_goal");
            if (wrapper) wrapper.hidden = !challenge;
            else goal.hidden = goal.labels[0].hidden = !challenge;
            date.labels[0].textContent = challenge ? "Challenge deadline:" : "Scheduled for:";
        }
        kind.addEventListener("change", update);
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
