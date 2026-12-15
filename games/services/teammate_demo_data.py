from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction

from games.community_models import Community, CommunityReport, Moderation
from games.models import Game
from games.teammate_models import ListingState, ParticipationState, TeamListing, TeamReport
from games.teammate_options import GameMode

from .community_access import approved_account, verified_demo_database
from .library_entries import add_catalog_game
from .teammate_actions import ListingDraft, change_listing_state, change_participation, create_listing, submit_request
from .teammate_moderation import report_listing, review_item


EXTRA_GAMES = (
    ("Tideglass Arena", "MOBA", ("Strategy",), "Redirect the tides to open lanes across a coral arena."),
    ("Canopy Crown", "MOBA", (), "Grow bridges between treetops and guide a convoy of beetles."),
    ("Winterseed", "Survival", ("Sandbox",), "Keep a greenhouse alive through a season without sunlight."),
    ("Driftwood Colony", "Survival", ("Adventure",), "Link floating farms and gather supplies after a storm."),
    ("Lantern League", "Sports", (), "Pass a glowing ball between moving goals in a rooftop stadium."),
    ("Skyline Strikers", "Sports", (), "Play a full season on pitches suspended over a city."),
    ("Prism Rivals", "Fighting", (), "Learn timing and movement in short matches between light sculptures."),
    ("Paper Champions", "Fighting", (), "Fold paper figures into new forms between tournament rounds."),
    ("Aurora Caravan", "RPG", ("Adventure",), "Guide a caravan through the seasons of a shared northern realm."),
    ("Last Beacon", "Action", ("Strategy",), "Keep the last lighthouse lit as islands disappear from the map."),
    ("Quiet Folio", "Puzzle", (), "Restore missing pages in a solo illustrated journal."),
    ("Uncharted Signal", "Unknown", (), "An early catalog entry for a fictional signal tracing game."),
)

# Independent local catalog facts for fictional games. A team setup is never a source of mode metadata.
GAME_MODES = {
    "Moon Circuit": GameMode.MULTIPLAYER.label, "Amber Quest": GameMode.CO_OP.label,
    "Orbital Freight": GameMode.CO_OP.label, "Runes of Glass": GameMode.CO_OP.label,
    "Cloud Orchard": GameMode.CO_OP.label, "Clockwork Atlas": GameMode.CO_OP.label,
    "Tideglass Arena": GameMode.MULTIPLAYER.label, "Canopy Crown": GameMode.MULTIPLAYER.label,
    "Winterseed": GameMode.CO_OP.label, "Driftwood Colony": GameMode.CO_OP.label,
    "Lantern League": GameMode.MULTIPLAYER.label, "Skyline Strikers": GameMode.MULTIPLAYER.label,
    "Prism Rivals": GameMode.MULTIPLAYER.label, "Paper Champions": GameMode.MULTIPLAYER.label,
    "Aurora Caravan": GameMode.MMO.label, "Last Beacon": GameMode.BATTLE_ROYALE.label,
    "Quiet Folio": "Single player",
}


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
    ("Tideglass Arena", "Coral Lane Academy", "Practice opening the side lanes before the tide turns.", "ranked_practice",
     "multiplayer", "competitive", "mid_laner", {"top_laner": 1, "jungler": 1, "carry": 1, "support": 1}),
    ("Canopy Crown", "Beetle Escort", "Learn to protect the convoy while switching between tree lanes.", "training",
     "multiplayer", "learning", "roamer", {"carry": 1, "support": 1, "jungler": 1}),
    ("Winterseed", "Greenhouse Keepers", "Collect seeds and fuel for the first frost. Two growers share the nursery.",
     "resource_gathering", "co_op", "cooperative", "farmer", {"farmer": 1, "gatherer": 2, "crafter": 1, "hunter": 1}),
    ("Driftwood Colony", "Raft Exchange", "Link the floating gardens with a trade route for spare crops.",
     "resource_gathering", "co_op", "relaxed", "trader", {"farmer": 2, "gatherer": 1, "crafter": 1}),
    ("Lantern League", "Rooftop Passing", "Practice short passes and rotate the front line after each goal.", "training",
     "multiplayer", "learning", "captain", {"goalkeeper": 1, "midfielder": 2, "forward": 1}),
    ("Skyline Strikers", "Skyline Cup Squad", "Try a full formation with a coach and eleven players.", "ranked_practice",
     "multiplayer", "competitive", "coach", {"goalkeeper": 1, "defender": 4, "midfielder": 4, "forward": 2}),
    ("Prism Rivals", "Timing Partners", "Take turns trying movement patterns at a comfortable pace.", "training",
     "multiplayer", "learning", "competitor", {"practice_partner": 1}),
    ("Paper Champions", "Fold Masters", "Try every paper form in a friendly round robin.", "casual_play",
     "multiplayer", "experimental", "coach", {"competitor": 3}),
    ("Aurora Caravan", "Polar Crossing", "Escort the caravan through the ice pass and unlock the northern chapter.",
     "campaign_progression", "mmo", "cooperative", "warrior", {"tank": 1, "healer": 2, "summoner": 1, "dps": 3, "buffer": 1}),
    ("Last Beacon", "Final Light", "Time the island switches and protect the final beacon.", "challenge_completion",
     "battle_royale", "strategic", "shot_caller", {"scout": 1, "anchor": 1, "controller": 1}),
    ("Lunar Pact", "Eclipse Archive", "Find the optional ending and collect the moonlit seals.", "achievement_hunting",
     "co_op", "completionist", "rogue", {"debuffer": 1, "mage": 1, "healer": 1, "summoner": 1}),
    ("Citadel Signals", "Beacon Chain", "Coordinate the evacuation across two districts.", "challenge_completion",
     "co_op", "strategic", "commander", {"tactician": 1, "economist": 1, "resource_manager": 1}),
    ("Northlight Tactics", "Northern Supply Line", "Finish the observatory campaign with limited resources.",
     "campaign_progression", "co_op", "strategic", "economist", {"commander": 1, "strategist": 1}),
    ("Pineforge Workshop", "Windmill Makers", "Connect the gears and automate the moving wooden platforms.",
     "creative_building", "co_op", "creative", "creator", {"programmer": 1, "designer": 2, "builder": 2}),
    ("Prism Boulevard", "Corner Notes", "Compare route notes and lap times on the changing streets.", "training",
     "multiplayer", "experimental", "driver", {"co_driver": 1, "mechanic": 1, "race_engineer": 1}),
    ("Gentle Gravity", "Habitat Crew", "Adjust the habitats and keep the robot migration on schedule.",
     "challenge_completion", "co_op", "cooperative", "engineer", {"technician": 2, "operator": 1}),
    ("Violet Vanguard", "Rover Rotation", "Practice switching team roles between rover checkpoints.", "training",
     "co_op", "learning", "in_game_leader", {"initiator": 1, "entry_fragger": 1, "sniper": 1, "support": 1}),
    ("Parallax Patrol", "Mirror Maze", "Solve the museum mirror challenge before the timer expires.",
     "puzzle_solving", "custom", "strategic", "controller", {"attacker": 1, "scout": 1, "puzzle_solver": 1}),
    ("Saltglass Archives", "Lost Narrators", "Map the islands in the order of the recovered stories.", "exploration",
     "co_op", "exploration", "collector", {"guide": 1, "explorer": 2}),
    ("Spindle Jump", "Loom Hoppers", "Try the beginner platforms and take turns leading the route.", "casual_play",
     "custom", "casual", "all_rounder", {"flex": 2}),
    ("Festival Frequencies", "Stage Rehearsal", "Restore the stage by playing the alternating rhythm sections.",
     "casual_play", "co_op", "relaxed", "team_leader", {"coordinator": 1, "general_player": 4}),
    ("Mirror Commons", "Double Reflection", "Work out the last set of beam puzzles without hints.", "puzzle_solving",
     "co_op", "cooperative", "puzzle_solver", {"puzzle_solver": 1}),
    ("Tideglass Arena", "Harbor Beginners", "Learn the map and rotate through the lanes without ranked pressure.",
     "training", "multiplayer", "learning", "support", {"carry": 1, "mid_laner": 1, "roamer": 1, "top_laner": 1}),

    # Private and historical examples are created through the same review and lifecycle actions.
    ("Gale Dispatch", "Hilltop Couriers", "Complete the final hill route with a navigator.", "challenge_completion",
     "co_op", "strategic", "driver", {"navigator": 1, "mechanic": 1}),
    ("Echo Locks", "Museum Clues", "Trace the sound patterns in the last vault.", "puzzle_solving",
     "co_op", "relaxed", "guide", {"puzzle_solver": 2}),
    ("Beacon Drift", "Snow Circuit", "Learn the snow course together and record clean laps.", "training",
     "multiplayer", "learning", "coach", {"driver": 2}),
    ("Fable Quarry", "Stone Stories", "Finish the last chapter and compare the two story paths.", "campaign_progression",
     "co_op", "cooperative", "mage", {"warrior": 1, "healer": 1}),
    ("Loft Architects", "Open Plan Studio", "Make a library loft with rotating shelves.", "creative_building",
     "co_op", "creative", "architect", {"designer": 1, "builder": 2}),
    ("Moss and Meteor", "Crater Survey", "Explore the crater and sketch the first settlement.", "exploration",
     "custom", "exploration", "explorer", {"guide": 1, "gatherer": 1}),
    ("Satellite Bop", "Rhythm Break", "Try the satellite introduction.", "achievement_hunting",
     "custom", "casual", "general_player", {"flex": 1}),
    ("Helix Run", "Spiral Sprint", "Reach the upper factory floor.", "casual_play",
     "custom", "experimental", "flex", {"general_player": 2}),
)


LIBRARIES = {
    "Demo Player 01": ("Star Foundry", "Amber Quest", "Moon Circuit", "Orbital Freight", "Last Beacon",
                       "Tideglass Arena", "Winterseed", "Prism Rivals", "Quiet Folio", "Uncharted Signal"),
    "Demo Organizer": ("Star Foundry", "Runes of Glass", "Cloud Orchard", "Lantern League", "Spindle Jump"),
    "Demo Moderator": ("Pineforge Workshop", "Driftwood Colony", "Aurora Caravan"),
    "Demo Observer": ("Quiet Folio",),
}

# The primary account can manage an occupied team and examples of each listing state.
PLAYER_LISTINGS = {"Greenhouse Keepers", "Corner Notes", "Hilltop Couriers", "Snow Circuit",
                   "Open Plan Studio", "Rhythm Break"}
TOPICS = {
    "sofia": ("First Shift", "Puzzle Workshop", "River Route Scouts", "Station Design Lab"),
    "varna": ("Trail of the Valley", "The Sky Gardeners", "Eclipse Archive", "Lost Narrators"),
    "burgas": ("Crater Line Crew", "Outpost Watch", "Corner Notes", "Hilltop Couriers"),
    "plovdiv": ("Lighthouse Network", "Relay Rookies", "Double Reflection", "Stage Rehearsal"),
    "ruse": ("Meadow Lights", "Mirror Maze", "Habitat Crew"),
}
PENDING_REVIEW = {"Open Plan Studio", "Crater Survey"}
CLOSED = {"Hilltop Couriers", "Museum Clues"}
ARCHIVED = {"Snow Circuit", "Stone Stories"}

# Numbers refer to synthetic player labels, never database IDs. Waiting requests are sent
# before approvals so the demo also includes requests for a role that filled in the meantime.
WAITING = {
    "Crater Line Crew": [(1, "driver"), (7, "mechanic")],
    "The Sky Gardeners": [(15, "gatherer")],
    "Trail of the Valley": [(3, "explorer")],
    "The Glassbound": [(9, "healer"), (10, "tank")],
    "Puzzle Workshop": [(8, "general_player")],
    "Last Train Crew": [(24, "operator")],
    "Lighthouse Network": [(1, "explorer")],
    "Outpost Watch": [(29, "defender")],
    "River Route Scouts": [(30, "scout")],
    "Night Shift": [(31, "operator")],
    "Relay Rookies": [(16, "general_player")],
    "Station Design Lab": [(33, "builder")],
    "Coral Lane Academy": [(20, "support"), (21, "jungler")],
    "Greenhouse Keepers": [(11, "gatherer"), (12, "hunter"), (13, "hunter")],
    "Raft Exchange": [(37, "farmer")],
    "Rooftop Passing": [(22, "forward")],
    "Skyline Cup Squad": [(23, "forward"), (24, "forward")],
    "Fold Masters": [(10, "competitor")],
    "Polar Crossing": [(6, "healer"), (7, "dps")],
    "Final Light": [(8, "controller")],
    "Eclipse Archive": [(39, "mage")],
    "Beacon Chain": [(44, "economist")],
    "Windmill Makers": [(46, "programmer"), (47, "designer")],
    "Corner Notes": [(25, "mechanic")],
    "Rover Rotation": [(18, "support")],
    "Mirror Maze": [(15, "scout")],
    "Lost Narrators": [(48, "guide")],
    "Stage Rehearsal": [(50, "general_player"), (51, "coordinator")],
    "Harbor Beginners": [(54, "roamer"), (55, "top_laner")],
    "Hilltop Couriers": [(38, "mechanic")],
    "Spiral Sprint": [(56, "general_player")],
}
CONFIRMED = {
    "Crater Line Crew": [(2, "driver")],
    "The Sky Gardeners": [(4, "builder")],
    "Trail of the Valley": [(1, "explorer"), (5, "collector")],
    "The Glassbound": [(6, "healer"), (7, "dps")],
    "Docking Practice": [(2, "pilot")],
    "Puzzle Workshop": [(9, "general_player")],
    "Last Train Crew": [(10, "engineer")],
    "Lighthouse Network": [(11, "builder")],
    "Outpost Watch": [(12, "defender"), (13, "scout")],
    "River Route Scouts": [(14, "driver")],
    "Night Shift": [(15, "operator")],
    "Station Design Lab": [(16, "operator")],
    "Coral Lane Academy": [(17, "top_laner"), (18, "carry"), (19, "jungler")],
    "Beetle Escort": [(20, "support"), (21, "carry")],
    "Greenhouse Keepers": [(22, "farmer"), (23, "crafter"), (24, "gatherer")],
    "Raft Exchange": [(25, "gatherer"), (26, "crafter")],
    "Rooftop Passing": [(27, "goalkeeper"), (28, "midfielder")],
    "Skyline Cup Squad": [(29, "goalkeeper"), (30, "defender"), (31, "defender"), (32, "defender"),
                          (33, "defender"), (34, "midfielder"), (35, "midfielder"), (36, "midfielder"),
                          (37, "midfielder"), (38, "forward")],
    "Fold Masters": [(39, "competitor")],
    "Polar Crossing": [(40, "tank"), (41, "healer"), (42, "summoner"), (43, "dps"), (44, "buffer")],
    "Final Light": [(1, "scout"), (45, "anchor")],
    "Eclipse Archive": [(46, "debuffer"), (47, "mage"), (48, "healer")],
    "Beacon Chain": [(49, "tactician"), (50, "resource_manager")],
    "Northern Supply Line": [(51, "commander"), (52, "strategist")],
    "Windmill Makers": [(53, "designer"), (54, "builder")],
    "Corner Notes": [(55, "co_driver")],
    "Habitat Crew": [(56, "technician")],
    "Rover Rotation": [(57, "initiator"), (3, "sniper")],
    "Mirror Maze": [(4, "attacker")],
    "Lost Narrators": [(5, "explorer")],
    "Loom Hoppers": [(6, "flex")],
    "Stage Rehearsal": [(7, "general_player"), (8, "general_player")],
    "Double Reflection": [(9, "puzzle_solver")],
    "Harbor Beginners": [(10, "mid_laner")],
    "Hilltop Couriers": [(11, "navigator")],
    "Snow Circuit": [(12, "driver"), (13, "driver")],
    "Stone Stories": [(1, "warrior"), (14, "healer")],
}


def seed_participation(team, players, role_map=None):
    def request(number, role):
        return submit_request(players[number], team.pk, role_map[role] if role_map else role, uuid4(), team.updated_at)

    def accept(number, role):
        entry = request(number, role)
        return change_participation(team.owner, team.pk, entry.pk, ParticipationState.ACCEPTED)

    for number, role in WAITING.get(team.title, ()):
        request(number, role)
    for number, role in CONFIRMED.get(team.title, ()):
        accept(number, role)
    if team.title == "Relay Rookies":
        change_participation(team.owner, team.pk, request(1, "general_player").pk, ParticipationState.REJECTED)
    elif team.title == "Meadow Lights":
        change_participation(players[1], team.pk, request(1, "general_player").pk, ParticipationState.CANCELLED)
    elif team.title == "Fold Masters":
        change_participation(players[1], team.pk, accept(1, "competitor").pk, ParticipationState.LEFT)


def seed_team_discovery(demo, *, games=None, profiles=None):
    if (not settings.DEBUG or getattr(settings, "COMMUNITY_DEMO", None) is not demo
            or not demo.teammates_enabled or not verified_demo_database(demo)):
        raise ValueError("Team fixtures require the protected Teammates demo.")
    users = get_user_model().objects.in_bulk(demo.accounts)
    if len(users) != len(demo.accounts) or not all(approved_account(user, demo) for user in users.values()):
        raise ValueError("The synthetic account list no longer matches the demo database.")
    roster = {account.label: users[pk] for pk, account in demo.accounts.items()}
    players = {n: roster[f"Demo Player {n:02}"] for n in range(1, 58)}
    moderator = roster["Demo Moderator"]
    if games is None:
        games = {game.title: game for game in Game.objects.all()}
    topics = {topic.slug: topic.pk for topic in Community.objects.filter(slug__in=TOPICS)}
    community_ids = {title: topics[slug] for slug, titles in TOPICS.items() for title in titles}

    # Keep one outer transaction for startup, with each action still using its normal validation and lock.
    with transaction.atomic():
        for label, titles in LIBRARIES.items():
            for title in titles:
                add_catalog_game(roster[label], games[title].pk)

        teams = {}
        for game, title, description, goal, mode, style, owner_role, roles in DISCOVERY_TEAMS:
            owner = players[1] if title in PLAYER_LISTINGS else roster["Demo Organizer"]
            role_map = None
            if profiles is not None:
                from .presentation_catalog import adapt_team
                setup = adapt_team(profiles[games[game].pk], roles, goal, mode, style)
                if not setup:
                    continue
                goal, mode, style, role_map = setup
                owner_role = "team_leader"
                roles = {role_map[key]: count for key, count in roles.items()}
                description = f"Join a {GameMode(mode).label.lower()} practice session. Roles describe how we plan to work together."
            draft = ListingDraft(games[game].pk, title, description, goal, mode, style, owner_role, community_ids.get(title))
            team = create_listing(owner, draft, roles, uuid4())
            if title in PENDING_REVIEW:
                continue
            decision = Moderation.REJECTED if title == "Rhythm Break" else Moderation.APPROVED
            team = review_item(moderator, TeamListing, team.pk, decision, team.updated_at)
            if decision == Moderation.REJECTED:
                continue
            seed_participation(team, players, role_map)
            teams[title] = team

        for title, number, category, decision in (
            ("Spiral Sprint", 17, "spam", CommunityReport.State.UPHELD),
            ("Beetle Escort", 1, "other", CommunityReport.State.DISMISSED),
            ("Museum Clues", 18, "spam", None),
            ("Mirror Maze", 19, "other", None),
        ):
            if profiles is not None and title not in teams:
                continue
            team = teams[title]
            report_listing(players[number], team.pk, category, team.updated_at)
            if decision:
                report = TeamReport.objects.get(team=team, reporter=players[number])
                review_item(moderator, TeamReport, report.pk, decision, team.updated_at)

        # Closing Museum Clues leaves a pending report tied to the earlier revision.
        for title, team in teams.items():
            if title in CLOSED or title in ARCHIVED:
                state = ListingState.CLOSED if title in CLOSED else ListingState.ARCHIVED
                change_listing_state(team.owner, team.pk, state, team.updated_at)
