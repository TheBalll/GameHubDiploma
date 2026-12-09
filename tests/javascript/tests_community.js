const test = require("node:test");
const assert = require("node:assert/strict");
const { matchesGenre, genreSummary, suggestedQuestion, filterURL } = require("../../games/static/games/js/community.js");

test("Genre Mosaic highlights exact catalog genre identifiers", () => {
    assert.equal(matchesGenre("2 10 13", "10"), true);
    assert.equal(matchesGenre("2 10 13", "1"), false);
    assert.equal(matchesGenre("", "1"), false);
    assert.equal(matchesGenre("1 2", ""), false);
});

test("Gaming DNA describes published genres and related titles without inventing counts", () => {
    assert.equal(genreSummary(["Strategy", "RPG"], undefined, []), "The snapshot includes Strategy, RPG.");
    assert.equal(genreSummary(["Strategy"], "Strategy", ["Star Foundry"]),
        "Strategy appears in the snapshot and is a catalog genre for Star Foundry.");
    assert.match(genreSummary(["Strategy"], "Strategy", []), /No displayed popular game has verified metadata/);
});

test("Discussion Starter replaces a placeholder with literal catalog text", () => {
    const templates = { general: "Why play {game}?", tips: "A tip for {game}?" };
    assert.equal(suggestedQuestion(templates, "tips", "A $& Story"), "A tip for A $& Story?");
    assert.equal(suggestedQuestion(templates, "constructor", "Sample"), "Why play Sample?");
    assert.equal(suggestedQuestion(templates, "tips", ""), "");
});

test("filter parameters keep their selected values and reset pagination", () => {
    const target = filterURL("/communities/?page=8", [["q", "racing & co-op"], ["scope", "mine"]], "http://localhost");
    assert.equal(target.pathname, "/communities/");
    assert.equal(target.searchParams.get("q"), "racing & co-op");
    assert.equal(target.searchParams.get("scope"), "mine");
    assert.equal(target.searchParams.has("page"), false);
});
