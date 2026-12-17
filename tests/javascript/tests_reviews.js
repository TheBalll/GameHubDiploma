const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {Script} = require("node:vm");

const script = new Script(readFileSync(join(__dirname, "../../games/static/games/js/reviews.js"), "utf8"));

function setup(withWarning = true) {
    let activeElement;
    const calls = [];
    const events = {};
    const element = (properties = {}) => ({
        hidden: false,
        disabled: false,
        focus() { activeElement = this; },
        addEventListener(name, handler) { this[name] = handler; },
        ...properties,
    });

    const reviewLink = element({
        href: "/reviews/42/edit/",
        dataset: {reviewId: "42", reviewRating: "7", reviewComment: "Existing review"},
    });
    const alertLink = element({href: reviewLink.href, dataset: {reviewId: "42"}});
    const existingRating = element();
    const existingComment = element();
    const average = element({textContent: "7.0"});
    const otherRating = element({textContent: "7/10"});
    const card = element({
        querySelector(selector) {
            return {".edit-review-btn": reviewLink, ".review-rating": existingRating, ".review-comment": existingComment}[selector];
        },
    });
    const warning = element({querySelector: () => alertLink});
    const dismiss = element({hidden: true, closest: () => warning});

    const modal = element({hidden: true});
    const form = element();
    const rating = element();
    const comment = element();
    const confirm = element();
    const cancel = element();
    const elements = {
        editReviewModal: modal, editReviewForm: form, editReviewRating: rating, editReviewComment: comment,
        editReviewError: element(), saveEditReview: confirm, cancelEditReview: cancel, "review-42": card,
    };

    script.runInNewContext({
        document: {
            getElementById: id => elements[id],
            querySelector: selector => ({
                ".review-conflict-dismiss": withWarning ? dismiss : null,
                "[data-gamehub-rating]": average,
            })[selector],
            querySelectorAll: selector => selector === "#reviews .review-rating" ? [existingRating, otherRating] : [],
            addEventListener(name, handler) {
                if (name === "DOMContentLoaded") handler();
                else events[name] = handler;
            },
            get activeElement() { return activeElement; },
        },
        FormData: class {},
        async fetch(url) {
            calls.push(url);
            return {
                ok: true, headers: {get: () => "application/json"},
                json: async () => ({success: true, review: {id: 42, rating: 9, comment: "Updated review"}}),
            };
        },
    });

    function click(selector, control) {
        let prevented = false;
        events.click({
            target: {closest: queried => queried === selector ? control : null},
            preventDefault() { prevented = true; },
        });
        return prevented;
    }

    function key(keyName, shiftKey = false) {
        let prevented = false;
        events.keydown({key: keyName, shiftKey, preventDefault() { prevented = true; }});
        return prevented;
    }

    return {
        alertLink, reviewLink, dismiss, warning, modal, form, rating, comment, confirm, existingRating, existingComment,
        average, calls, click, key, get activeElement() { return activeElement; },
    };
}

test("the warning opens the existing review editor without a network request", () => {
    const ui = setup();
    assert.equal(ui.click(".edit-review-btn", ui.alertLink), true);
    assert.equal(ui.modal.hidden, false);
    assert.equal(ui.form.action, "/reviews/42/edit/");
    assert.equal(ui.rating.value, "7");
    assert.equal(ui.comment.value, "Existing review");
    assert.equal(ui.activeElement, ui.rating);
    assert.equal(ui.key("Tab", true), true);
    assert.equal(ui.activeElement, ui.confirm);
    assert.equal(ui.key("Tab"), true);
    assert.equal(ui.activeElement, ui.rating);
    ui.key("Escape");
    assert.equal(ui.modal.hidden, true);
    assert.equal(ui.warning.hidden, false);
    assert.equal(ui.activeElement, ui.alertLink);
    assert.equal(ui.calls.length, 0);
});

test("the warning reopens the editor with the last saved values from the review card", async () => {
    const ui = setup();
    ui.click(".edit-review-btn", ui.alertLink);
    await ui.form.submit({preventDefault() {}});
    assert.equal(ui.modal.hidden, true);
    assert.equal(ui.warning.hidden, false);
    assert.equal(ui.existingRating.textContent, "9/10");
    assert.equal(ui.average.textContent, "8.0");
    assert.equal(ui.existingComment.textContent, "Updated review");
    ui.click(".edit-review-btn", ui.alertLink);
    assert.equal(ui.rating.value, 9);
    assert.equal(ui.comment.value, "Updated review");
    assert.deepEqual(ui.calls, ["/reviews/42/edit/"]);
});

test("dismissing the warning keeps the review in place and moves focus to its Edit Review link", () => {
    const ui = setup();
    assert.equal(ui.dismiss.hidden, false);
    ui.click(".review-conflict-dismiss", ui.dismiss);
    assert.equal(ui.warning.hidden, true);
    assert.equal(ui.modal.hidden, true);
    assert.equal(ui.activeElement, ui.reviewLink);
    assert.equal(ui.reviewLink.dataset.reviewComment, "Existing review");
    assert.equal(ui.calls.length, 0);
});

test("the review card still opens its editor when there is no conflict warning", () => {
    const ui = setup(false);
    assert.equal(ui.click(".edit-review-btn", ui.reviewLink), true);
    assert.equal(ui.modal.hidden, false);
    assert.equal(ui.comment.value, "Existing review");
    assert.equal(ui.calls.length, 0);
});
