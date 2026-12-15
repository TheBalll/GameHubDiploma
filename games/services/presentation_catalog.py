"""Build the social examples from a public, canonical catalog projection."""

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone

from games.models import CommunityEvent, CommunityPost, Game, IgdbFeatureName, IgdbGameMetadata
from games.teammate_options import Playstyle, RoleCategory, TeamObjective
from .community_access import verified_demo_database
from .community_actions import publish_statistics
from .community_catalog import build_snapshot, canonical_games, eligible_games
from .community_demo_data import (
    DEMO_GAMES, PUBLISHED_CITIES, seed_communities, seed_discussions, seed_events,
)
from .complete_demo_data import seed_people
from .igdb import igdb_cover_url
from .teammate_builder import GENRE_TEMPLATES, builder_catalog, valid_ids
from .teammate_demo_data import DISCOVERY_TEAMS, EXTRA_GAMES, seed_team_discovery


def catalog_sample():
    # Only public catalog fields cross the pipe. Never use a normal database row ID as a demo key.
    rows = eligible_games().filter(igdb_id__gt=0).exclude(title="").order_by("igdb_id").only(
        "title", "genre", "description", "release_year", "igdb_id", "steam_id"
    )[:400]
    games = canonical_games(rows)
    facts = IgdbGameMetadata.objects.filter(pk__in=[key for _, key in games.values()]).values(
        "igdb_id", "genres", "themes", "game_modes", "similar_games", "cover_image_id", "total_rating"
    )
    metadata = {row["igdb_id"]: row for row in facts}
    labels = list(IgdbFeatureName.objects.filter(kind__in=["genres", "themes", "game_modes"]).values(
        "kind", "igdb_id", "name"
    ))
    entries = []
    for game, key in games.values():
        if not game.title.strip():
            continue
        row = metadata.get(key, {})
        entries.append(dict(igdb_id=key, title=game.title.strip(), description=game.description,
                            genre=game.genre, release_year=game.release_year,
                            background_image=igdb_cover_url(row.get("cover_image_id")) or ""))
    return entries, list(metadata.values()), labels


def presentation_profiles(games):
    """Use only informal roles unless a taxonomy entry is backed by a specific catalog genre."""
    profiles = builder_catalog(games)
    for profile in profiles.values():
        # A racing tag alone does not establish a navigator or engineering crew.
        if profile["template"] != "puzzle" or not profile["modes"]:
            profile["template"] = RoleCategory.GENERAL
    return profiles


def _assign_slots(games, profiles):
    # The offline names are internal scenario keys only. Never insert them as games.
    team_keys = {row[0] for row in DISCOVERY_TEAMS}
    slots = sorted((*DEMO_GAMES, *EXTRA_GAMES), key=lambda row: row[0] not in team_keys)
    used = set()
    mapping = {}
    for key, genre, *_ in slots:
        category = GENRE_TEMPLATES.get(genre.casefold())
        def priority(game):
            supported = profiles[game.pk]["modes"]
            match = any(GENRE_TEMPLATES.get(name.strip().casefold()) == category for name in game.genre.split(","))
            return (key in team_keys and not supported, game.pk in used, not match, not game.background_image, game.pk)
        selected = min(games, key=priority)
        used.add(selected.pk)
        mapping[key] = selected
    return mapping


def _adapt_social_text():
    # Fixture discussions describe fictional mechanics. Keep their social relationships only.
    prompts = (
        "What would you recommend to a new player? Share one tip from your own experience.",
        "Which part took the longest to learn? What finally made it click?",
        "Which details did you notice on a second playthrough?",
        "What makes this game stand out among other games in the genre?",
    )
    posts = list(CommunityPost.objects.filter(game__isnull=False).select_related("game"))
    for post in posts:
        post.title = f"{post.get_category_display()} · {post.game.title}"[:160]
        post.content = prompts[post.pk % len(prompts)]
    CommunityPost.objects.bulk_update(posts, ["title", "content"])
    events = list(CommunityEvent.objects.filter(game__isnull=False).select_related("game"))
    for event in events:
        event.category = "gaming_night"
        event.title = f"Game night · {event.game.title}"[:160]
        event.description = "A fictional discussion about the game and different ways to play."
    CommunityEvent.objects.bulk_update(events, ["title", "description", "category"])


def adapt_team(profile, counts, goal, mode, style):
    modes = profile["modes"]
    if not modes:
        return None
    mode = mode if mode in modes else modes[0]
    roles = ["general_player", "flex", "all_rounder", "coordinator", "captain", "team_leader"]
    if profile["template"] == "puzzle":
        roles.insert(0, "puzzle_solver")
    role_map = dict(zip(counts, roles))
    if goal not in {TeamObjective.TRAINING, TeamObjective.CASUAL_PLAY, TeamObjective.CHALLENGE_COMPLETION}:
        goal = TeamObjective.CASUAL_PLAY if style == Playstyle.RELAXED else TeamObjective.TRAINING
    if style in {Playstyle.CREATIVE, Playstyle.EXPLORATION, Playstyle.COMPLETIONIST}:
        style = Playstyle.LEARNING
    return goal, mode, style, role_map


@transaction.atomic
def seed_presentation(demo, players, organizer):
    if not (getattr(settings, "PRESENTATION_CHILD", False) and demo is settings.COMMUNITY_DEMO
            and demo.complete and verified_demo_database(demo)):
        raise ValueError("Expected an isolated presentation database.")
    entries, facts, labels = settings.PRESENTATION_CATALOG
    now = timezone.now()
    IgdbFeatureName.objects.bulk_create(IgdbFeatureName(**row, observed_at=now) for row in labels)
    IgdbGameMetadata.objects.bulk_create(IgdbGameMetadata(**row) for row in facts)
    names = {row["igdb_id"]: row["name"] for row in labels if row["kind"] == "genres"}
    genres = {row["igdb_id"]: [names[k] for k in valid_ids(row["genres"]) if k in names] for row in facts}
    games = Game.objects.bulk_create(Game(**item) for item in entries)
    for game in games:
        tags = genres.get(game.igdb_id)
        if tags:
            game.genre = ", ".join(tags)[:100]
    Game.objects.bulk_update(games, ["genre"])
    users = {demo.accounts[u.pk].label: u for u in User.objects.filter(pk__in=demo.accounts)}
    profiles = presentation_profiles({game.pk: game for game in games})
    slots = _assign_slots(games, profiles) if games else {}
    seed_people(users, slots, now)
    if not slots:
        return
    communities, members = seed_communities(demo.assets, players, slots)
    seed_discussions(players, slots, communities, members)
    seed_events(slots, communities, organizer)
    _adapt_social_text()
    for city in PUBLISHED_CITIES:
        if build_snapshot(communities[city]):
            publish_statistics(communities[city])
    seed_team_discovery(demo, games=slots, profiles=profiles)
