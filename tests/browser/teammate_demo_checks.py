"""Check the real temporary dataset before browser actions change it."""

from collections import Counter
from hashlib import sha256

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models import F
from django.test.utils import CaptureQueriesContext

from games.models import Game, IgdbFeatureName, IgdbGameMetadata
from games.services.community_catalog import related_game_ids
from games.services.library_entries import add_catalog_game
from games.services.teammate_builder import builder_catalog, builder_templates
from games.services.teammate_discovery import card_data, visible_listings, with_cards
from games.services.teammate_fit import playstyle_fit
from games.teammate_models import TeamListing, TeamParticipation, TeamPosition, TeamReport
from games.teammate_options import ROLES, GameMode, Playstyle, TeamObjective


def prepare_split_group(demo):
    """Put the two Star Foundry listings at positions 12 and 13 for one test viewer."""
    pk = next(pk for pk, account in demo.accounts.items() if account.label == "Demo Moderator")
    viewer = get_user_model().objects.get(pk=pk)
    for title in ("Amber Quest", "Canopy Crown", "Cedar Station", "Clockwork Atlas", "Cloud Orchard",
                  "Comet Relay", "Copper Sentinel", "Last Beacon", "Star Foundry"):
        add_catalog_game(viewer, Game.objects.get(title=title).pk)


def verify_catalog(demo):
    users = get_user_model().objects.in_bulk()
    assert len(users) == len(demo.accounts) == 60
    assert {demo.accounts[pk].label for pk, user in users.items() if user.has_usable_password()} == {
        "Demo Player 01", "Demo Moderator", "Demo Organizer", "Demo Observer",
    }
    games = Game.objects.in_bulk()
    covers = {sha256((demo.assets / f"game-{game.igdb_id}.png").read_bytes()).digest() for game in games.values()}
    assert len(games) == len(covers) == 54
    assert len({game.genre for game in games.values()} - {"Unknown"}) == 16
    catalog = builder_catalog(games)
    profiles = {game.title: catalog[pk] for pk, game in games.items()}
    assert {profile["template"] for profile in profiles.values()} == builder_templates().keys()
    assert profiles["Winterseed"] == {"template": "survival", "modes": ["co_op"]}
    assert profiles["Tideglass Arena"] == {"template": "moba", "modes": ["multiplayer"]}
    assert profiles["Star Foundry"] == {"template": "strategy", "modes": []}
    assert profiles["Uncharted Signal"] == {"template": "general", "modes": []}
    assert not IgdbGameMetadata.objects.filter(pk=Game.objects.get(title="Uncharted Signal").igdb_id).exists()
    solo = IgdbGameMetadata.objects.get(pk=Game.objects.get(title="Quiet Folio").igdb_id)
    assert IgdbFeatureName.objects.get(kind="game_modes", igdb_id__in=solo.game_modes).name == "Single player"
    assert profiles["Quiet Folio"] == {"template": "puzzle", "modes": []}
    print("PASS H.10 synthetic logins, distinct artwork, all templates, missing and solo metadata", flush=True)


def verify_fit(cards):
    shift = cards["First Shift"]
    exact = dict(role="builder", mode="co_op", playstyle="strategic", objective="training")
    partial = dict(role="builder", mode="multiplayer", playstyle="casual", objective="exploration")
    for preferences, label in (
        (exact, "Great fit"),
        (dict(exact, playstyle="casual"), "Good fit"),
        (partial, "Some things in common"),
        (dict(partial, role="driver"), "Different preferences"),
        ({}, "Tell us a little more"),
        (dict(playstyle="strategic", objective="training"), "Tell us a little more"),
    ):
        result = playstyle_fit(shift, preferences)
        assert result["label"] == label, result
    other_game = related_game_ids(Game.objects.get(title="Moon Circuit"))
    assert playstyle_fit(shift, exact, other_game)["category"] == "No Fit"
    for title, role, mode, style, goal, available, free in (
        ("Crater Line Crew", "driver", "multiplayer", "relaxed", "training", True, 2),
        ("The Glassbound", "healer", "co_op", "cooperative", "campaign_progression", False, 2),
        ("Docking Practice", "pilot", "co_op", "learning", "training", False, 0),
    ):
        card = cards[title]
        result = playstyle_fit(card, dict(role=role, mode=mode, playstyle=style, objective=goal))
        assert result["label"] == "Great fit" and card["available"] == free
        assert result["availability"].startswith("Preferred role available" if available else "Preferred role unavailable")
    print("PASS H.10 five fit labels, game identity, coverage, occupied role and full team", flush=True)


def verify_dataset(demo):
    with connection.cursor() as cursor:
        assert cursor.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not cursor.execute("PRAGMA foreign_key_check").fetchall()
    verify_catalog(demo)
    teams = TeamListing.objects.all()
    assert teams.count() == 46 and TeamPosition.objects.count() == 139
    roles = set(teams.values_list("owner_role", flat=True))
    roles.update(TeamPosition.objects.values_list("role", flat=True))
    assert roles == ROLES.keys()
    assert Counter(teams.values_list("moderation_status", flat=True)) == {"approved": 42, "pending": 2, "rejected": 2}
    assert Counter(teams.values_list("lifecycle", flat=True)) == {"open": 42, "closed": 2, "archived": 2}
    for field, options in (("mode", GameMode), ("objective", TeamObjective), ("playstyle", Playstyle)):
        assert set(teams.values_list(field, flat=True)) == set(options.values)
    assert Counter(TeamParticipation.objects.values_list("status", flat=True)) == {
        "pending": 39, "accepted": 66, "rejected": 1, "cancelled": 3, "left": 1, "ended": 4,
    }
    assert not TeamParticipation.objects.filter(position__isnull=False).exclude(
        position__team=F("team"), position__role=F("requested_role"),
    ).exists()
    assert Counter(TeamReport.objects.values_list("status", flat=True)) == {"pending": 2, "dismissed": 1, "upheld": 1}
    pending = TeamReport.objects.filter(status="pending")
    assert pending.filter(listing_revision=F("team__updated_at")).count() == 1
    visible = visible_listings(demo)
    with CaptureQueriesContext(connection) as single:
        card_data(with_cards(visible).first())
    with CaptureQueriesContext(connection) as batch:
        cards = {team.title: card_data(team) for team in with_cards(visible)}
    assert len(single) == len(batch) == 2
    assert len(cards) == 38 and sum(card["available"] == 0 for card in cards.values()) == 3
    assert cards["Greenhouse Keepers"]["groups"]["hunter"]["available"] == 1
    hunters = TeamParticipation.objects.filter(team__title="Greenhouse Keepers", status="pending", requested_role="hunter")
    assert hunters.count() == 2
    print("PASS H.10 database integrity, role coverage, participation, reports and fixed card query count", flush=True)
    verify_fit(cards)
