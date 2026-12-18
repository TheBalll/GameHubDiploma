from collections import defaultdict

from django.conf import settings
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from games.community_models import Community, CommunityGameInterest, CommunityMembership
from games.models import Game, IgdbFeatureName, IgdbGameMetadata, LibraryEntry, SteamIgdbIdentity

from .catalog_identity import confirmed_steam_igdb_links
from .community_access import asset_path
from .steam_products import catalog_game_is_non_game


SNAPSHOT_LIMIT = 6
COHORT_MINIMUM = 10
CELL_MINIMUM = 5
PICKER_SIZE = 12


def active_communities():
    return Community.objects.filter(is_active=True)


def with_membership(query, user_id):
    return query.annotate(joined=Exists(CommunityMembership.objects.filter(community=OuterRef("pk"), user_id=user_id)))


def snapshot_filter(field, value):
    paths = (Q(**{f"statistics_snapshot__{field}__{index}": value}) for index in range(SNAPSHOT_LIMIT))
    first, *rest = paths
    for part in rest:
        first |= part
    return first


def catalog_communities(user_id, *, mine=False, games_only=False, search="", city="", game=None, genre=None):
    query = with_membership(active_communities(), user_id)
    if games_only:
        query = query.filter(game__isnull=False)
    if mine:
        query = query.filter(joined=True)
    if search:
        city_match = Q(game__isnull=True) & (
            Q(name__icontains=search) | Q(description__icontains=search) | Q(city_theme__icontains=search)
        )
        query = query.filter(Q(game__title__icontains=search) | city_match)
    if city:
        query = query.filter(city_theme=city)
    if game:
        query = query.filter(Q(game_id=game) | snapshot_filter("game_ids", game))
    if genre:
        query = query.filter(snapshot_filter("genre_ids", genre))
    return query.select_related("game").alias(is_game=Q(game__isnull=False)).order_by("is_game", "name", "pk")


def snapshot_ids(community, key):
    return (community.statistics_snapshot or {}).get(key, [])[:SNAPSHOT_LIMIT]


def catalog_filters():
    active = active_communities().order_by()
    cities = active.filter(game__isnull=True).order_by("city_theme").values_list("city_theme", flat=True).distinct()[:100]
    ids = defaultdict(set)
    for snapshot in active.exclude(statistics_published_at=None).values_list("statistics_snapshot", flat=True).iterator():
        for key in ("game_ids", "genre_ids"):
            ids[key].update(snapshot.get(key, [])[:SNAPSHOT_LIMIT])
    return {
        "cities": cities,
        "filter_games": Game.objects.filter(pk__in=ids["game_ids"]).order_by("title", "pk")[:100],
        "filter_genres": IgdbFeatureName.objects.filter(
            kind=IgdbFeatureName.Kind.GENRE, igdb_id__in=ids["genre_ids"],
        ).order_by("name", "igdb_id")[:100],
    }


def eligible_games():
    return Game.objects.filter(~catalog_game_is_non_game(timezone.now()))


def canonical_games(games):
    """Use explicit catalog IDs first and confirmed aliases for Steam-only entries."""
    games = list(games)
    aliases = confirmed_steam_igdb_links({game.steam_id for game in games if game.steam_id and not game.igdb_id})
    direct = eligible_games().in_bulk(set(aliases.values()), field_name="igdb_id") if aliases else {}
    result = {}
    for game in games:
        alias = aliases.get(game.steam_id)
        candidate = direct.get(alias) if not game.igdb_id else None
        if candidate and candidate.steam_id not in {None, game.steam_id}:
            continue
        result[game.pk] = (candidate or game, game.igdb_id or alias)
    return result


def related_game_ids(game):
    canonical = canonical_games(eligible_games().filter(pk=game.pk)).get(game.pk)
    if canonical is None:
        return set()
    catalog_game, igdb_id = canonical
    ids = {catalog_game.pk}
    if igdb_id:
        aliases = SteamIgdbIdentity.objects.filter(
            metadata_id=igdb_id, status=SteamIgdbIdentity.Status.MATCHED,
        ).values("steam_app_id")
        candidates = eligible_games().filter(igdb_id__isnull=True, steam_id__in=aliases)
        ids.update(pk for pk, (matched, _) in canonical_games(candidates).items() if matched.pk == catalog_game.pk)
    return ids


def catalog_picker(search):
    if not search:
        return []
    matches = eligible_games().filter(title__icontains=search).order_by("title", "pk")[: PICKER_SIZE * 2]
    distinct = {game.pk: game for game, _ in canonical_games(matches).values()}
    return list(distinct.values())[:PICKER_SIZE]


def genre_metadata(igdb_ids):
    records = IgdbGameMetadata.objects.filter(pk__in={value for value in igdb_ids if value})
    by_game = {
        record.pk: set(value for value in (record.genres or []) if type(value) is int and value > 0)
        for record in records.only("igdb_id", "genres") if isinstance(record.genres, list)
    }
    names = dict(IgdbFeatureName.objects.filter(
        kind=IgdbFeatureName.Kind.GENRE, igdb_id__in=set().union(*by_game.values()),
    ).values_list("igdb_id", "name"))
    return by_game, names


def library_entries_for_games(user_id, games):
    """Match existing confirmed aliases so the library keeps its original entry."""
    games = list(games)
    igdb_ids = {game.igdb_id for game in games if game.igdb_id}
    linked_apps = SteamIgdbIdentity.objects.filter(
        status=SteamIgdbIdentity.Status.MATCHED, metadata_id__in=igdb_ids,
    ).values("steam_app_id")
    entries = LibraryEntry.objects.filter(user_id=user_id)
    direct = {entry.game_id: entry for entry in entries.filter(game_id__in=[game.pk for game in games])}
    aliases = list(entries.filter(game__igdb_id__isnull=True, game__steam_id__in=linked_apps).select_related("game"))
    canonical = canonical_games(entry.game for entry in aliases)
    for entry in aliases:
        candidate = canonical.get(entry.game_id)
        if candidate:
            direct.setdefault(candidate[0].pk, entry)
    return direct


def snapshot_context(community, user_id):
    games = eligible_games().in_bulk(snapshot_ids(community, "game_ids"))
    canonical = canonical_games(games.values())
    by_game, names = genre_metadata({igdb for _, igdb in canonical.values()}) if canonical else ({}, {})
    genres = list(IgdbFeatureName.objects.filter(
        kind=IgdbFeatureName.Kind.GENRE, igdb_id__in=snapshot_ids(community, "genre_ids"),
    ).order_by("name", "igdb_id"))
    entries = library_entries_for_games(user_id, games.values()) if games else {}
    labels = dict(LibraryEntry.STATUS_CHOICES)
    cards = []
    for game in sorted(games.values(), key=lambda item: (item.title.casefold(), item.pk)):
        _, igdb = canonical.get(game.pk, (game, None))
        ids = sorted(by_game.get(igdb, set()) & names.keys())
        cards.append({
            "game": game,
            "cover": asset_path(game.background_image),
            "genre_ids": ids,
            "genre_names": sorted((names[genre_id] for genre_id in ids), key=str.casefold),
            "catalog_genre": game.genre if game.genre.strip().casefold() not in {"unknown", "steam game"} else "",
            "library_status": labels.get(entries[game.pk].status) if game.pk in entries else None,
        })
    return {"popular_games": cards, "popular_genres": genres}


def build_snapshot(community):
    allowed = settings.COMMUNITY_DEMO.accounts
    interests = CommunityGameInterest.objects.filter(
        membership__community=community, membership__user__is_active=True, membership__user_id__in=allowed,
    ).values_list("membership__user_id", "membership__user__username", "game_id").iterator()
    choices = [(user, game) for user, username, game in interests if allowed[user].username == username]
    if len({user for user, _ in choices}) < COHORT_MINIMUM:
        return None

    canonical = canonical_games(eligible_games().filter(pk__in={game for _, game in choices}))
    cohort = {user for user, game in choices if game in canonical}
    if len(cohort) < COHORT_MINIMUM:
        return None
    by_game, names = genre_metadata({igdb for _, igdb in canonical.values()})
    game_users, genre_users = defaultdict(set), defaultdict(set)
    cards = {}
    for user, game_id in choices:
        if game_id not in canonical:
            continue
        game, igdb = canonical[game_id]
        cards[game.pk] = game
        game_users[game.pk].add(user)
        for genre in by_game.get(igdb, ()):
            if genre in names:
                genre_users[genre].add(user)

    def publishable(items, label):
        return sorted(
            (key for key, users in items.items() if CELL_MINIMUM <= len(users) <= len(cohort) - CELL_MINIMUM),
            key=lambda key: (label(key).casefold(), key),
        )[:SNAPSHOT_LIMIT]

    games = publishable(game_users, lambda key: cards[key].title)
    genres = publishable(genre_users, names.__getitem__)
    return {"game_ids": games, "genre_ids": genres} if games or genres else None
