from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model

from games.community_models import Community, Moderation
from games.models import Game
from games.teammate_models import ParticipationState

from .community_access import verified_demo_database
from .library_entries import add_catalog_game
from .teammate_actions import ListingDraft, change_participation, create_listing, submit_request, write_team


# These are fictional team setups for the demonstration catalog.
DISCOVERY_TEAMS = (
    ("Moon Circuit", "Crater Line Crew", "Practice clean laps and turn calls together.", "training", "multiplayer",
     "relaxed", "race_engineer", {"driver": 2, "mechanic": 1}),
    ("Cloud Orchard", "The Sky Gardeners", "Build a garden and connect its floating islands.", "creative_building",
     "co_op", "creative", "architect", {"builder": 2, "gatherer": 1}),
    ("Star Foundry", "First Shift", "Balance storage, power and production on a growing station.", "training",
     "co_op", "strategic", "strategist", {"resource_manager": 1, "builder": 2}),
    ("Amber Quest", "Trail of the Valley", "Map the valley and look for the old monuments.", "exploration",
     "co_op", "exploration", "guide", {"explorer": 2, "collector": 1}),
    ("Runes of Glass", "The Glassbound", "Gather artifacts and practice covering different roles.", "campaign_progression",
     "co_op", "cooperative", "mage", {"healer": 1, "tank": 1, "dps": 2}),
    ("Orbital Freight", "Docking Practice", "Practice approaches and cargo handoffs on a short route.", "training",
     "co_op", "learning", "dispatcher", {"pilot": 1}),
    ("Clockwork Atlas", "Puzzle Workshop", "Work through the rolling atlas one chapter at a time.", "puzzle_solving",
     "co_op", "casual", "puzzle_solver", {"general_player": 2}),
    ("Cedar Station", "Last Train Crew", "Set the signals and get the woodland train ready.", "challenge_completion",
     "co_op", "cooperative", "dispatcher", {"engineer": 1, "operator": 1}),
    ("Signal Harbor", "Lighthouse Network", "Restore the beacons and share tools between crews.", "resource_gathering",
     "co_op", "strategic", "coordinator", {"builder": 1, "explorer": 1}),
    ("Copper Sentinel", "Outpost Watch", "Practice holding the outpost during a short match.", "ranked_practice",
     "multiplayer", "competitive", "in_game_leader", {"defender": 2, "scout": 1}),
    ("Neon Rapids", "River Route Scouts", "Look for alternate routes along the flooded railway.", "exploration",
     "co_op", "experimental", "navigator", {"driver": 1, "scout": 1}),
    ("Star Foundry", "Night Shift", "Try a different production layout and finish optional tasks.", "achievement_hunting",
     "co_op", "completionist", "engineer", {"builder": 1, "operator": 1}),
    ("Comet Relay", "Relay Rookies", "Get comfortable with the timing of the handoffs.", "casual_play",
     "multiplayer", "learning", "coach", {"general_player": 2}),
    ("Meadow Switch", "Meadow Lights", "Practice the rhythm changes at an easy pace.", "casual_play",
     "custom", "relaxed", "flex", {"general_player": 1}),
    ("Astral Switchyard", "Station Design Lab", "Try a new layout for the busiest transfer platforms.", "creative_building",
     "co_op", "creative", "designer", {"builder": 1, "operator": 1}),
)


def seed_team_discovery(demo):
    if getattr(settings, "COMMUNITY_DEMO", None) is not demo or not demo.teammates_enabled or not verified_demo_database(demo):
        raise ValueError("Team fixtures require the protected Teammates demo.")
    users = get_user_model().objects.in_bulk(demo.accounts)
    roster = {account.label: users[pk] for pk, account in demo.accounts.items()}
    organizer = roster["Demo Organizer"]
    player = roster["Demo Player 01"]
    second = roster["Demo Player 02"]
    games = {game.title: game for game in Game.objects.filter(title__in={row[0] for row in DISCOVERY_TEAMS})}
    community = Community.objects.get(slug="sofia")
    for game_title in ("Star Foundry", "Amber Quest", "Moon Circuit"):
        add_catalog_game(player, games[game_title].pk)

    for index, (game_title, title, description, goal, mode, style, owner_role, roles) in enumerate(DISCOVERY_TEAMS):
        draft = ListingDraft(games[game_title].pk, title, description, goal, mode, style, owner_role,
                             community.pk if index % 4 == 2 else None)
        team = create_listing(organizer, draft, roles, uuid4())
        team.moderation_status = Moderation.APPROVED
        write_team(organizer, lambda _demo: team.save(update_fields=["moderation_status", "updated_at"]))
        if index in (0, 5):
            entry = submit_request(second, team.pk, next(iter(roles)), uuid4(), team.updated_at)
            change_participation(organizer, team.pk, entry.pk, ParticipationState.ACCEPTED)
