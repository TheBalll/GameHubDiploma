from datetime import timedelta

from django.utils import timezone

from games.community_models import (
    Community, CommunityComment, CommunityEvent, CommunityGameInterest, CommunityMembership, CommunityPost,
    CommunityPostLike, Moderation,
)
from games.models import Game, IgdbFeatureName, IgdbGameMetadata

from .community_demo_art import demo_cover


# Genre names have stable IDs within the synthetic catalog.
GENRES = ("Racing", "Strategy", "Adventure", "Action", "Simulation", "RPG", "Sandbox",
          "Puzzle", "Co-op", "Platformer", "Stealth", "Rhythm")
DEMO_GAMES = (
    ("Moon Circuit", "Racing", (), "Find a clean racing line through a crater-side circuit."),
    ("Star Foundry", "Strategy", (), "Guide a growing station by balancing power, storage and production."),
    ("Amber Quest", "Adventure", (), "Follow a cartographer's notes through a valley of ancient monuments."),
    ("Signal Harbor", "Strategy", ("Co-op",), "Restore a lighthouse network by coordinating small crews."),
    ("Orbital Freight", "Simulation", (), "Run a cargo shuttle and negotiate difficult orbital approaches."),
    ("Runes of Glass", "RPG", (), "Build a spellbook from artifacts scattered through a broken glass city."),
    ("Neon Rapids", "Adventure", (), "Explore a flooded rail system from a small electric boat."),
    ("Copper Sentinel", "Action", (), "Protect a mining outpost through carefully timed defensive encounters."),
    ("Cloud Orchard", "Sandbox", (), "Grow a floating garden and connect its islands with handmade bridges."),
    ("Lunar Pact", "RPG", (), "Build a travelling party around choices that reshape a moonlit city."),
    ("Clockwork Atlas", "Puzzle", (), "Fit gears, maps and constellations together to unlock a rolling atlas."),
    ("Comet Relay", "Racing", ("Platformer",), "Carry a relay beacon across shifting orbital platforms."),
    ("Meadow Switch", "Rhythm", (), "Restore lights across a meadow by learning changing musical phrases."),
    ("Parallax Patrol", "Stealth", (), "Navigate a floating museum using reflections and light sensors."),
    ("Astral Switchyard", "Strategy", ("Simulation",), "Route miniature trains through a busy space terminal."),
    ("Marble Frontier", "Strategy", ("RPG",), "Manage a travelling expedition and train a party of pioneers."),
    ("Ember Observatory", "Simulation", ("Adventure",), "Maintain a mountain telescope and map unusual stars."),
    ("Glyph Garden", "RPG", ("Simulation",), "Raise magical plants for a community of wandering scholars."),
    ("Cedar Station", "Simulation", ("Co-op",), "Operate a woodland rail station with a small team."),
    ("Tempest Cartographers", "Adventure", ("Sandbox",), "Map windy islands with tools you build between trips."),
    ("Moss and Meteor", "Sandbox", ("RPG",), "Design a crater settlement and meet fictional explorers."),
    ("Echo Locks", "Puzzle", ("Stealth",), "Open museum vaults in an exploration puzzle about sound."),
    ("Prism Boulevard", "Racing", ("Action",), "Race courier routes through streets that shift after each lap."),
    ("Gale Dispatch", "Racing", ("Adventure",), "Deliver parcels across windswept hillside circuits."),
    ("Beacon Drift", "Racing", (), "Tune a drift kart for a series of compact snow tracks."),
    ("Copper Gardens", "Action", ("Adventure",), "Recover mechanical gardens through acrobatic encounters."),
    ("Saltglass Archives", "Adventure", ("RPG",), "Piece together an island's folklore from its rescued archives."),
    ("Fable Quarry", "RPG", ("Adventure",), "Play the apprentices rebuilding a quarry town's workshop."),
    ("Pineforge Workshop", "Sandbox", (), "Build moving wooden contraptions in a freeform workshop."),
    ("Hollow Sundial", "Puzzle", ("Adventure",), "Trace shadows across overgrown plazas to uncover hidden paths."),
    ("Violet Vanguard", "Action", ("Co-op",), "Protect a shared rover using complementary tools and roles."),
    ("Mirror Commons", "Co-op", ("Puzzle",), "Route beams between mirrors that each player sees differently."),
    ("Spindle Jump", "Platformer", (), "Traverse a textile mill by riding looms and conveyor belts."),
    ("Satellite Bop", "Rhythm", ("Platformer",), "Cross a broken satellite to the beat of its repair tools."),
    ("Lantern Underpass", "Stealth", ("Puzzle",), "Deliver a museum model without waking its clockwork keepers."),
    ("Gentle Gravity", "Simulation", (), "Balance gravity in a small model habitat for migrating robots."),
    ("Northlight Tactics", "Strategy", (), "Plot turn-based patrol routes through a frozen observatory."),
    ("Citadel Signals", "Strategy", ("Stealth",), "Plan an evacuation with beacons that also give away positions."),
    ("Palace of Riddles", "Puzzle", (), "Match tile patterns to power a palace's old lifts."),
    ("Helix Run", "Action", ("Platformer",), "Climb a spiral factory before machinery blocks each level."),
    ("Loft Architects", "Sandbox", ("Simulation",), "Turn simple loft blueprints into working community spaces."),
    ("Festival Frequencies", "Rhythm", ("Co-op",), "Coordinate musical sequences to restore an abandoned stage."),
)

# Cohorts are fictional and independent of where any participant lives.
CITY_PROFILES = {
    "Sofia": ("Star Foundry", "Orbital Freight", "Runes of Glass"),
    "Burgas": ("Moon Circuit", "Neon Rapids", "Copper Sentinel"),
    "Varna": ("Amber Quest", "Cloud Orchard", "Lunar Pact"),
    "Plovdiv": ("Signal Harbor", "Clockwork Atlas", "Comet Relay"),
    "Ruse": ("Meadow Switch", "Parallax Patrol", "Astral Switchyard"),
    "Stara Zagora": ("Copper Gardens", "Violet Vanguard"),
    "Pleven": ("Echo Locks", "Palace of Riddles"),
    "Veliko Tarnovo": ("Fable Quarry", "Saltglass Archives"),
}
PUBLISHED_CITIES = ("Sofia", "Burgas", "Varna", "Plovdiv")

TOPICS = {
    "Sofia": (
        ("What makes a strong opening strategy?", "tips", "Star Foundry", "I usually build storage before training a second crew. How do you pace the first three turns?"),
        ("Cargo routes worth practicing", "discussions", "Orbital Freight", "Which approach helped you land with a full cargo hold and limited fuel?"),
        ("Beginner builds with two spell slots", "recommendations", "Runes of Glass", "I found a shield spell and a movement spell useful together. What would you pick for an early run?"),
        ("Do workshop queues need a pause tool?", "general", None, "A pause can help new players read the board. Which management games handle this well?"),
    ),
    "Burgas": (
        ("Clean laps on the lunar ridge", "tips", "Moon Circuit", "The ridge has a wide exit but an awkward crest. Which braking point makes the next bend easier?"),
        ("Taking the quiet tunnel route", "discussions", "Neon Rapids", "Is it worth slowing down to read the tunnel map before taking the branch near the locks?"),
        ("First upgrades for a defensive build", "recommendations", "Copper Sentinel", "I keep switching between a sturdier shield and a faster dodge. What combinations feel balanced?"),
        ("What makes a satisfying time trial?", "general", None, "A good time trial makes each mistake understandable. What feedback do you look for?"),
    ),
    "Varna": (
        ("Reading the valley map without markers", "tips", "Amber Quest", "The monuments are stronger clues than the compass for me. Which one helped you orient yourself?"),
        ("Build a garden with a single bridge", "discussions", "Cloud Orchard", "What would you place in the centre of a small island before you start expanding outward?"),
        ("Two-party composition ideas", "recommendations", "Lunar Pact", "I like a travelling party with skills outside combat. What mix helped you see more of the story?"),
        ("Exploration games with useful notebooks", "general", None, "Which games make a map or journal feel like part of the world?"),
    ),
    "Plovdiv": (
        ("Coordinating the lighthouse repair", "tips", "Signal Harbor", "We rotate the lookout and tool roles when a repair stalls. How do you split responsibilities?"),
        ("Alternate solution to the brass wheel", "discussions", "Clockwork Atlas", "The outer ring can turn independently. Did that change the order in which you solved the puzzle?"),
        ("Relay routes for careful jumping", "recommendations", "Comet Relay", "The low route gives more room to recover. Which course would you recommend to a beginner?"),
        ("Learning a new genre in one evening", "general", None, "Which short games give players enough time to learn one satisfying mechanic?"),
    ),
    "Ruse": (
        ("Practice phrases for the meadow", "tips", "Meadow Switch", "Are there phrases you can practise at a slower tempo before trying the full pattern?"),
        ("Museum reflections and routes", "discussions", "Parallax Patrol", "What route helps you see where the light sensors look before you move past them?"),
        ("Switchyard layouts with fewer jams", "recommendations", "Astral Switchyard", "Which terminal layout separates local and long-distance cargo effectively?"),
        ("Audio cues that replace a marker", "general", None, "Which subtle audio cues helped you learn a game mechanic?"),
    ),
    "Stara Zagora": (
        ("When a dodge beats a new tool", "tips", "Copper Gardens", "What garden encounter works well when you prioritise movement over unlocking another tool?"),
        ("Sharing rover roles", "discussions", "Violet Vanguard", "Which pairs of abilities work together when speed matters and the route gets narrow?"),
        ("Favourite short action loops", "recommendations", "Copper Gardens", "Which challenge introduced a useful technique in just a few attempts?"),
        ("Controller settings worth adjusting", "general", None, "Which settings make action sequences easier to read without changing their rules?"),
    ),
    "Pleven": (
        ("Solving an echo before opening a door", "tips", "Echo Locks", "How do you record which rooms repeat a tone so you can test the right combination later?"),
        ("A useful order for the lift puzzle", "discussions", "Palace of Riddles", "The lift labels are easy to miss. Which clue made the arrangement click for you?"),
        ("Puzzle co-op with simple rules", "recommendations", "Mirror Commons", "I enjoy games that let each player learn a different piece of the answer."),
        ("Hint systems that preserve discovery", "general", None, "What makes a hint helpful when you still want to solve most of a puzzle yourself?"),
    ),
    "Veliko Tarnovo": (
        ("A noncombat route through the quarry", "tips", "Fable Quarry", "Which apprenticeship opens a second way to solve the workshop dispute?"),
        ("Sorting recovered island stories", "discussions", "Saltglass Archives", "Do you organise the stories by narrator or by the place mentioned on the first page?"),
        ("RPGs with a useful short quest log", "recommendations", "Fable Quarry", "Which games capture important choices without filling the log with tiny steps?"),
        ("Useful companions beyond combat", "general", None, "What is an interesting way for a partner character to help with travel or dialogue?"),
    ),
}

COMMENTS = (
    "I tried the slower route first. It left enough room to recover when I missed a cue.",
    "Writing down one decision per attempt made it much easier to see which change helped.",
    "I would practise the opening in isolation and then use the same setup for a complete run.",
    "Reading the environment before opening the menu helped me understand what the tutorial meant.",
)


def slugify_city(city):
    return city.lower().replace(" ", "-")


def seed_catalog(assets, port, *, teammates=False):
    cover = demo_cover
    catalog = DEMO_GAMES
    genres = list(GENRES)
    modes = {}
    if teammates:
        from .teammate_demo_art import game_cover
        from .teammate_demo_data import EXTRA_GAMES, GAME_MODES

        cover = game_cover
        catalog += EXTRA_GAMES
        modes = GAME_MODES
        for _, genre, _, _ in EXTRA_GAMES:
            if genre != "Unknown" and genre not in genres:
                genres.append(genre)
    now = timezone.now()
    genre_ids = {name: index for index, name in enumerate(genres, 1)}
    mode_ids = {name: index for index, name in enumerate(sorted(set(modes.values())), 1)}
    IgdbFeatureName.objects.bulk_create(
        IgdbFeatureName(kind=kind, igdb_id=key, name=name, observed_at=now)
        for kind, features in (("genres", genre_ids), ("game_modes", mode_ids))
        for name, key in features.items()
    )
    games = Game.objects.bulk_create(
        Game(title=title, genre=genre, description=description, release_year=2021 + index % 5,
             developer="GameHub Demo Studio", igdb_id=index,
             background_image=f"http://127.0.0.1:{port}" + cover(assets, f"game-{index}", title, genre, index))
        for index, (title, genre, _, description) in enumerate(catalog, 1)
    )
    tags = {index: {genre_ids[name] for name in (genre, *extra)}
            for index, (_, genre, extra, _) in enumerate(catalog, 1) if genre in genre_ids}
    IgdbGameMetadata.objects.bulk_create(
        IgdbGameMetadata(igdb_id=game.igdb_id, genres=sorted(tags[game.igdb_id]),
                         game_modes=[mode_ids[modes[game.title]]] if game.title in modes else None,
                         similar_games=[other for other in tags if other != game.igdb_id and tags[other] & tags[game.igdb_id]][:5])
        for game in games if game.igdb_id in tags
    )
    return {game.title: game for game in games}


def seed_communities(assets, players, games):
    communities = {}
    members = {}
    interests = []
    for city_index, (city, profile) in enumerate(CITY_PROFILES.items()):
        slug = slugify_city(city)
        community = Community.objects.create(
            name=f"{city} Gaming", slug=slug, city_theme=city, country_code="BG",
            cover_asset=demo_cover(assets, f"city-{slug}", f"{city} Gaming", games[profile[0]].genre, city_index + 1, banner=True),
            description=(
                f"A fictional city-themed club exploring {', '.join(dict.fromkeys(games[title].genre for title in profile))}. "
                "Explore game strategies and moderated discussions."
            ),
        )
        cohort_size = 18 if len(profile) == 3 else 7
        offset = 1 + city_index * 7
        cohort = [players[1 + (offset + index) % (len(players) - 1)] for index in range(cohort_size)]
        if city != "Pleven":
            cohort[0] = players[0]
        rows = CommunityMembership.objects.bulk_create(CommunityMembership(community=community, user=user) for user in cohort)
        for index, row in enumerate(rows):
            interests.append(CommunityGameInterest(membership=row, game=games[profile[index % len(profile)]]))
        communities[city] = community
        members[city] = cohort
    CommunityGameInterest.objects.bulk_create(interests)
    return communities, members


def seed_discussions(players, games, communities, members):
    comments, likes = [], []
    for city_index, (city, topics) in enumerate(TOPICS.items()):
        community, cohort = communities[city], members[city]
        posts = CommunityPost.objects.bulk_create(
            CommunityPost(community=community, author=cohort[index], title=title, content=content, category=category,
                          game=games.get(title_game), moderation_status=Moderation.APPROVED)
            for index, (title, category, title_game, content) in enumerate(topics)
        )
        for index, post in enumerate(posts):
            commenters = [cohort[(index + shift) % len(cohort)] for shift in range(1, 4)]
            if index == 0 and players[0] in cohort:
                commenters[-1] = players[0]
            comments.extend(
                CommunityComment(post=post, author=author, content=COMMENTS[(city_index + index + shift) % len(COMMENTS)],
                                 moderation_status=Moderation.APPROVED)
                for shift, author in enumerate(commenters)
            )
            likes.extend(CommunityPostLike(post=post, user=cohort[(index + shift) % len(cohort)]) for shift in range(1, 5))
    CommunityComment.objects.bulk_create(comments)
    CommunityPostLike.objects.bulk_create(likes)
    CommunityPost.objects.bulk_create(
        CommunityPost(community=communities[city], author=players[0], title=title, category="tips", game=games[title_game],
                      content=content, moderation_status=status)
        for city, title, title_game, content, status in (
            ("Sofia", "A guide to bottlenecks in the foundry", "Star Foundry", "Which exact steps would help a new player identify a storage bottleneck?", Moderation.PENDING),
            ("Burgas", "A Moon Circuit practice checklist", "Moon Circuit", "I want to trim the checklist to three points before resubmitting.", Moderation.REJECTED),
            ("Varna", "Lessons from the first garden build", "Cloud Orchard", "I am reviewing which bridge designs work for smaller islands.", Moderation.PENDING),
            ("Plovdiv", "An outline for a lighthouse quick guide", "Signal Harbor", "I am revising the order of the repairs for a new guide.", Moderation.REJECTED),
        )
    )


def seed_events(games, communities, organizer):
    now = timezone.now()
    state = CommunityEvent.State
    rows = (
        ("Moon Circuit Time Trial", "Sofia", "racing", 2, state.SCHEDULED, "Moon Circuit"),
        ("Star Foundry Strategy Night", "Plovdiv", "strategy", 5, state.SCHEDULED, "Star Foundry"),
        ("Cooperative Board Games", "Burgas", "board", -2, state.COMPLETED, None),
        ("Tabletop Story Workshop", "Ruse", "tabletop", 8, state.CANCELLED, None),
        ("Copper Sentinel Challenge Board", "Burgas", "competitive", 4, state.SCHEDULED, "Copper Sentinel"),
        ("Signal Harbor Crew Simulation", "Plovdiv", "casual", 6, state.SCHEDULED, "Signal Harbor"),
        ("Simulation Design Showcase", "Sofia", "video", -4, state.COMPLETED, "Orbital Freight"),
        ("Glass City Scenario Review", "Veliko Tarnovo", "gaming_night", 9, state.SCHEDULED, "Runes of Glass"),
    )
    CommunityEvent.objects.bulk_create(
        CommunityEvent(community=communities[city], organizer=organizer, game=games.get(catalog_game), title=title,
                       description="A fictional programme for a facilitated gaming activity in the demo.",
                       category=category, scheduled_at=now + timedelta(days=days), age_category=CommunityEvent.Age.ALL_AGES,
                       supervision=CommunityEvent.Supervision.FACILITATED, moderation_status=Moderation.APPROVED, event_status=status)
        for title, city, category, days, status, catalog_game in rows
    )
