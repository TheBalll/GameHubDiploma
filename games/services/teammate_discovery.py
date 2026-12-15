from django.db.models import BigIntegerField, Case, Count, Exists, F, OuterRef, Prefetch, Q, Value, When
from django.db.models.functions import Lower

from games.community_models import Moderation
from games.models import LibraryEntry
from games.teammate_models import ListingState, ParticipationState, TeamListing
from games.teammate_options import ROLES

from .community_access import asset_path
from .community_catalog import canonical_games, eligible_games
from .teammate_actions import configured_positions
from .teammate_access import active_demo_ids, moderated_listings, practice_team, practice_teams
from .teammate_participation import team_composition


SORTING = {
    "newest": ("-created_at", "-pk"),
    "updated": ("-updated_at", "-pk"),
    "open": ("-open_places", "-created_at", "-pk"),
    "game": ("game_name", "-created_at", "-pk"),
}
CAPACITIES = {"small": (2, 4), "medium": (5, 8), "large": (9, 12)}


def visible_listings(demo, *, accounts=None):
    valid_owners = active_demo_ids(demo) if accounts is None else accounts
    return moderated_listings(TeamListing.objects.all()).filter(
        Q(community__isnull=True) | Q(community__is_active=True), owner_id__in=valid_owners,
        lifecycle=ListingState.OPEN, moderation_status=Moderation.APPROVED,
    )


def library_game_map(user, listings):
    saved = LibraryEntry.objects.filter(user=user).values("game_id")
    candidates = eligible_games().filter(Q(pk__in=saved) | Q(pk__in=listings.values("game_id")))
    canonical = canonical_games(candidates)
    saved_canonical_ids = {canonical[game_id][0].pk for (game_id,) in saved.values_list("game_id") if game_id in canonical}
    return {pk: game for pk, (game, _) in canonical.items() if game.pk in saved_canonical_ids}


def discovery_results(listings, filters, library_games=None):
    query = listings
    if library_games is not None:
        query = query.filter(game_id__in=library_games)
    if q := filters.get("q"):
        matches = Q(title__icontains=q) | Q(game__title__icontains=q)
        if library_games:
            aliases = [pk for pk, game in library_games.items() if q.casefold() in game.title.casefold()]
            matches |= Q(game_id__in=aliases)
        query = query.filter(matches)
    for form_key, lookup in (("mode", "mode"), ("playstyle", "playstyle"), ("objective", "objective"),
                             ("genre", "game__genre__iexact"), ("community", "community_id")):
        if value := filters.get(form_key):
            query = query.filter(**{lookup: value})

    if filters.get("role") or filters.get("category"):
        places = configured_positions().filter(team=OuterRef("pk"), occupied=False)
        if role := filters.get("role"):
            places = places.filter(role=role)
        if category := filters.get("category"):
            places = places.filter(role__in=[key for key, definition in ROLES.items() if category in definition[2]])
        query = query.filter(Exists(places))

    query = query.annotate(
        team_size=Value(1) + Count("positions", filter=Q(positions__retired_at__isnull=True), distinct=True),
        placed=Count("participations", filter=Q(participations__status=ParticipationState.ACCEPTED), distinct=True),
    ).annotate(open_places=F("team_size") - 1 - F("placed"))
    if minimum := filters.get("places"):
        query = query.filter(open_places__gte=int(minimum))
    if size := filters.get("capacity"):
        query = query.filter(team_size__range=CAPACITIES[size])

    sort = SORTING[filters.get("sort") or "newest"]
    if library_games is not None:
        aliases = [(pk, game) for pk, game in library_games.items() if pk != game.pk]
        query = query.annotate(
            game_group=Case(*(When(game_id=pk, then=Value(game.pk)) for pk, game in aliases),
                            default=F("game_id"), output_field=BigIntegerField()),
            game_name=Case(*(When(game_id=pk, then=Value(game.title.lower())) for pk, game in aliases),
                           default=Lower("game__title")),
        )
        sort = ("game_name", "game_group", *(field for field in sort if field != "game_name"))
    else:
        query = query.annotate(game_name=Lower("game__title"))
    return query.order_by(*sort)


def with_cards(query):
    return query.select_related("game", "community").prefetch_related(Prefetch(
        "positions", queryset=configured_positions().order_by("number"), to_attr="team_positions",
    ))


def practice_cards(user, *, game=None):
    listings = practice_teams(user)
    if game is not None:
        listings = listings.filter(game=game)
    return [card_data(team) for team in with_cards(listings)]


def card_data(team, library_game=None):
    game = library_game or team.game
    return {
        "practice": practice_team(team), "team": team, "game": game, "cover": asset_path(game.background_image),
        **team_composition(team),
        "library_game": library_game,
    }
