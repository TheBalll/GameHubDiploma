const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { Script } = require("node:vm");

const script = new Script(readFileSync(join(__dirname, "../../games/static/games/js/teammates-builder.js"), "utf8"));

test("uses supported practice categories and recalculates the preview without editing the form", () => {
    const node = () => ({
        listeners: {},
        addEventListener(name, callback) { this.listeners[name] = callback; },
        focus() {},
    });
    const field = (value, options) => ({
        ...node(), value, options: options.map(value => ({ value, textContent: value })),
    });
    const fields = {
        game_id: field("first", ["first", "second"]),
        objective: field("resource", ["resource", "training"]),
        playstyle: field("cooperative", ["cooperative", "competitive"]),
        mode: field("custom", ["custom", "co_op"]),
    };
    const panel = {};
    for (const key of ["goal-hint", "setup-status", "review-setup", "builder", "template-source", "template-summary",
        "template-roles", "template-mode", "setup-description", "setup-mode", "keep-setup", "apply-setup"]) {
        panel[`[data-${key}]`] = node();
    }
    panel["[data-setup-dialog]"] = { showModal() {}, close() {} };
    const template = (label, owner, roles) => ({
        label, owner, goal: "training",
        variants: {
            resource: { roles, playstyle: "cooperative" },
            training: { roles, playstyle: "cooperative" },
        },
    });
    const data = {
        "teammate-builder-data": {
            templates: {
                survival: template("Survival", "explorer", { gatherer: 2, resource_manager: 1 }),
                tactical: template("Tactical", "scout", { defender: 1, support: 1 }),
                general: template("General", "support", { support: 2 }),
            },
            occupied: {},
            goal_templates: { resource: ["survival"] },
            style_templates: { competitive: ["tactical"] },
        },
        "teammate-role-data": Object.fromEntries(
            ["explorer", "gatherer", "resource_manager", "scout", "defender", "support"].map(role => [role, [role]]),
        ),
    };
    const document = {
        getElementById: id => ({ textContent: JSON.stringify(data[id]) }),
        querySelector: selector => panel[selector],
    };
    const window = { teammateRoles: { suggest() {} } };
    script.runInNewContext({ document, window });
    const form = {
        dataset: { maxSize: 12 },
        elements: { namedItem: name => fields[name] },
        hasAttribute: attribute => attribute === "data-practice",
    };
    const catalog = {
        first: { title: "Known local game", templates: ["tactical", "survival"], modes: ["co_op"] },
        second: { title: "Unclassified local game", templates: ["general"], modes: [] },
    };
    let applied;
    const builder = window.teammateBuilder.setup(form, catalog, value => { applied = JSON.parse(JSON.stringify(value)); });
    const change = (name, value) => {
        fields[name].value = value;
        fields[name].listeners.change();
    };

    builder.resize(3);
    assert.match(panel["[data-template-source]"].textContent, /Survival/);
    assert.match(panel["[data-template-summary]"].textContent, /3 people/);
    assert.match(panel["[data-template-roles]"].textContent, /gatherer × 1.*resource_manager × 1/);
    assert.equal(applied, undefined);
    change("objective", "training");
    change("playstyle", "competitive");
    builder.resize(5);
    assert.match(panel["[data-template-source]"].textContent, /Tactical/);
    assert.match(panel["[data-template-summary]"].textContent, /competitive.*5 people/);
    panel["[data-apply-setup]"].listeners.click();
    assert.deepEqual(applied, { owner: "scout", roles: { defender: 2, support: 2 }, playstyle: "competitive", mode: "co_op" });
    change("game_id", "second");
    assert.match(panel["[data-template-source]"].textContent, /General team setup/);
    assert.match(panel["[data-template-mode]"].textContent, /No verified team mode/);
});
