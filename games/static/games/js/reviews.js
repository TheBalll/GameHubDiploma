
document.addEventListener("DOMContentLoaded", function () {

    // ELEMENTS
    const editModal = document.getElementById("editReviewModal");
    const editForm = document.getElementById("editReviewForm");
    const editRating = document.getElementById("editReviewRating");
    const editComment = document.getElementById("editReviewComment");
    const editError = document.getElementById("editReviewError");
    const editSave = document.getElementById("saveEditReview");
    const editCancel = document.getElementById("cancelEditReview");
    const conflictDismiss = document.querySelector(".review-conflict-dismiss");

    let editingReviewId = null;
    let editingReviewButton = null;
    let editTrigger = null;
    let editBusy = false;

    if (conflictDismiss) {
        conflictDismiss.hidden = false;
    }

    // HELPERS
    function showError(element, message) {
        if (!element) return;

        element.textContent = message;
        element.hidden = false;
    }


    function hideError(element) {
        if (!element) return;

        element.textContent = "";
        element.hidden = true;
    }


    function getValidationMessage(errors) {
        if (!errors) {
            return "Please check your information.";
        }

        const messages = Object.values(errors).flatMap(
            fieldErrors => fieldErrors.map(error => error.message)
        );

        return messages.join(" ") || "Please check your information.";
    }


    // SEND DATA TO DJANGO
    async function submitForm(url, formData) {

        const response = await fetch(url, {
            method: "POST",
            credentials: "same-origin",
            body: formData,
            headers: {
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json"
            }
        });

        if (response.redirected) {
            window.location.assign(response.url);
            throw new Error("Authentication required.");
        }

        const contentType = response.headers.get("content-type") || "";

        if (!contentType.includes("application/json")) {
            throw new Error("Unexpected server response.");
        }

        const data = await response.json();

        if (!response.ok) {

            if (data.errors) {
                throw new Error(getValidationMessage(data.errors));
            }

            throw new Error(data.message || "Request failed.");
        }

        if (!data.success) {
            throw new Error(data.message || "Request failed.");
        }

        return data;
    }


    function findReviewEditLink(trigger) {
        return document.getElementById(`review-${trigger.dataset.reviewId}`)?.querySelector(".edit-review-btn");
    }


    document.addEventListener("click", function (event) {

        if (conflictDismiss && event.target.closest(".review-conflict-dismiss") === conflictDismiss) {
            const conflict = conflictDismiss.closest(".review-conflict");
            const editLink = findReviewEditLink(conflict.querySelector(".edit-review-btn"));
            conflict.hidden = true;
            editLink?.focus();
            return;
        }

        const button = event.target.closest(".edit-review-btn");

        if (!button || !editModal || !editForm) {
            return;
        }

        const reviewEditLink = findReviewEditLink(button);
        if (!reviewEditLink) {
            return;
        }

        event.preventDefault();

        editingReviewId = button.dataset.reviewId;
        editingReviewButton = reviewEditLink;
        editTrigger = button;

        editForm.action = reviewEditLink.href;

        editRating.value = reviewEditLink.dataset.reviewRating;
        editComment.value = reviewEditLink.dataset.reviewComment;

        hideError(editError);

        editModal.hidden = false;
        editRating.focus();

    });


    // CLOSE EDIT REVIEW MODAL
    function closeEditModal() {

        if (editBusy || !editModal) {
            return;
        }

        editModal.hidden = true;

        editingReviewId = null;
        editingReviewButton = null;
        editTrigger?.focus();
        editTrigger = null;

    }


    if (editCancel) {
        editCancel.addEventListener("click", closeEditModal);
    }


    if (editModal) {

        editModal.addEventListener("click", function (event) {

            if (event.target === editModal) {
                closeEditModal();
            }

        });

    }


    document.addEventListener("keydown", function (event) {

        if (!editModal || editModal.hidden) {
            return;
        }

        if (event.key === "Escape") {
            closeEditModal();
        }

        if (event.key === "Tab") {
            const lastControl = editSave.disabled ? editCancel : editSave;
            if (event.shiftKey && document.activeElement === editRating) {
                event.preventDefault();
                lastControl.focus();
            } else if (!event.shiftKey && document.activeElement === lastControl) {
                event.preventDefault();
                editRating.focus();
            }
        }

    });


    // SAVE EDITED REVIEW
    if (editForm && editSave) {

        editForm.addEventListener("submit", async function (event) {

            event.preventDefault();

            if (!editingReviewId || editBusy) {
                return;
            }

            editBusy = true;

            editSave.disabled = true;
            editSave.textContent = "Saving...";

            hideError(editError);

            try {

                const result = await submitForm(
                    editForm.action,
                    new FormData(editForm)
                );

                const card = document.getElementById(
                    `review-${editingReviewId}`
                );

                if (card) {

                    // UPDATE RATING
                    const rating = card.querySelector(
                        ".review-rating"
                    );

                    if (rating) {
                        rating.textContent = `${result.review.rating}/10`;
                        const average = document.querySelector("[data-gamehub-rating]");
                        if (average) {
                            const scores = Array.from(document.querySelectorAll("#reviews .review-rating"),
                                item => Number.parseFloat(item.textContent));
                            average.textContent = (scores.reduce((total, score) => total + score, 0) / scores.length).toFixed(1);
                        }
                    }

                    // UPDATE COMMENT
                    const comment = card.querySelector(
                        ".review-comment"
                    );

                    if (comment) {
                        comment.textContent = result.review.comment;
                    }

                }

                // UPDATE DATA FOR NEXT EDIT
                if (editingReviewButton) {

                    editingReviewButton.dataset.reviewRating =
                        result.review.rating;

                    editingReviewButton.dataset.reviewComment =
                        result.review.comment;

                }

                editBusy = false;
                closeEditModal();

            } catch (error) {

                console.error(error);
                showError(editError, error.message);

            } finally {

                editBusy = false;

                editSave.disabled = false;
                editSave.textContent = "Save Changes";

            }

        });

    }

});
