"""Private statistics computed from the owner's saved data. No provider requests."""

from collections import Counter
from heapq import nlargest

from django.core.exceptions import PermissionDenied
from django.db.models import Count, F

from games.models import Game, LibraryEntry, Review, SteamAccount, SteamOwnedGame

from .catalog_identity import confirmed_steam_igdb_links
from .community_catalog import canonical_games, eligible_games, genre_metadata
from .library_matching import library_matches
from .preference_profile import GENRE_PLACEHOLDERS
from .steam_products import load_steam_products, non_game_product_type


FAVORITE_RATINGS = range(8, 11)


def _collection(user):
    # Only project the identity, title and status/time fields needed for matching.
    fields = ("game_id", "game__title", "game__steam_id", "game__igdb_id")
    library = list(LibraryEntry.objects.filter(user=user).select_related("game").only(
        *fields, "status",
    ).order_by(F("added_at").desc(nulls_last=True), "-pk"))
    owned = list(SteamOwnedGame.objects.filter(steam_account__user=user).select_related("game").only(
        *fields, "steam_app_id", "name", "playtime_minutes",
    ))
    apps = {row.steam_app_id for row in owned}
    apps.update(row.game.steam_id for row in library if row.game.steam_id)
    products = load_steam_products(apps)
    links, matches = library_matches(library, owned, products)
    aliases = confirmed_steam_igdb_links(apps)
    # A cached mapping cannot override an explicit pair in either direction.
    pairs = Game.objects.filter(steam_id__isnull=False, igdb_id__isnull=False)
    direct = dict(pairs.filter(steam_id__in=apps).values_list("steam_id", "igdb_id"))
    reverse = dict(pairs.filter(igdb_id__in=aliases.values()).values_list("igdb_id", "steam_id"))
    aliases = {app: igdb for app, igdb in aliases.items() if reverse.get(igdb, app) == app}
    aliases.update(direct)

    def identity(game):
        igdb = game.igdb_id or aliases.get(game.steam_id)
        if igdb:
            return ("igdb", igdb)
        return ("steam", game.steam_id) if game.steam_id else ("gamehub", game.pk)

    # A linked local record without external IDs can still have confirmed Steam evidence.
    linked_ids = {game.pk: aliases[app] for app, game in links.items()
                  if app in aliases and game and not game.igdb_id and not game.steam_id}
    saved, game_keys = {}, {}
    for entry in library:
        if non_game_product_type(products.get(entry.game.steam_id)):
            continue
        key = ("igdb", linked_ids[entry.game_id]) if entry.game_id in linked_ids else identity(entry.game)
        game_keys[entry.game_id] = key
        # The newest dated entry wins when two historical rows are now aliases.
        saved.setdefault(key, entry.status)

    # A title alone cannot claim a game already identified by a different AppID.
    reserved = {("igdb", igdb) for igdb in aliases.values()}
    reserved.update(identity(game) for game in links.values() if game)
    steam = {}
    for entry in owned:
        app = entry.steam_app_id
        if non_game_product_type(products.get(app)):
            continue
        if app in aliases:
            key = ("igdb", aliases[app])
        elif links[app]:
            key = identity(links[app])
        else:
            match = game_keys.get(matches.get(app))
            key = match if match and match not in reserved else ("steam", app)
        previous = steam.get(key)
        # Repeated ownership evidence must not double the recorded minutes.
        if previous is None or (entry.playtime_minutes is not None and (
            previous.playtime_minutes is None or entry.playtime_minutes > previous.playtime_minutes
        )):
            steam[key] = entry
    return saved, steam


def _favorite_genres(reviews):
    # Count each highly rated game once per genre, even across catalog aliases.
    liked = reviews.filter(rating__in=FAVORITE_RATINGS).values("game_id")
    games = eligible_games().filter(pk__in=liked).only("genre", "steam_id", "igdb_id")
    unique = {}
    for game, igdb in canonical_games(games).values():
        unique.setdefault((igdb, None if igdb else game.pk), game.genre)
    by_game, names = genre_metadata({igdb for igdb, _ in unique if igdb})
    totals = Counter()
    labels = {}
    for (igdb, _), genre in unique.items():
        known = [names[key] for key in by_game.get(igdb, ()) if key in names]
        tags = {}
        for label in known or genre.split(","):
            key = label.strip().casefold()
            if key and key not in GENRE_PLACEHOLDERS:
                tags[key] = label.strip()
        labels.update(tags)
        totals.update(tags.keys())
    ordered = sorted(totals, key=lambda key: (-totals[key], key))
    return [(labels[key], totals[key]) for key in ordered if totals[key] >= 2][:5]


def _duration(minutes):
    if minutes is None:
        return None
    hours, remainder = divmod(minutes, 60)
    if hours and remainder:
        return f"{hours} h {remainder} min"
    return f"{hours} h" if hours else f"{minutes} min"


def profile_statistics(user):
    if not user.is_authenticated or not user.is_active or user.pk is None:
        raise PermissionDenied
    saved, steam = _collection(user)
    overlap = len(saved.keys() & steam.keys())
    statuses = Counter(saved.values())
    reviews = Review.objects.filter(user=user)
    ratings = dict(reviews.values("rating").annotate(total=Count("pk")).values_list("rating", "total"))
    distribution = [(value, ratings.get(value, 0)) for value in range(1, 11)]
    rated = sum(count for _, count in distribution)
    minutes = [game.playtime_minutes for game in steam.values() if game.playtime_minutes is not None]
    top = nlargest(3, (game for game in steam.values() if game.playtime_minutes),
                   key=lambda game: (game.playtime_minutes, -game.steam_app_id))
    return {
        "total": len(saved) + len(steam) - overlap,
        "saved": len(saved), "steam": len(steam), "overlap": overlap,
        "gamehub_only": len(saved) - overlap, "steam_only": len(steam) - overlap,
        "statuses": [(label, statuses[key]) for key, label in LibraryEntry.STATUS_CHOICES],
        "completed": statuses["completed"],
        "completion_rate": 100 * statuses["completed"] / len(saved) if saved else None,
        "reviews": sum(ratings.values()),
        "rated": rated,
        "average": sum(value * count for value, count in distribution) / rated if rated else None,
        "distribution": distribution,
        "genres": _favorite_genres(reviews) if any(value in ratings for value in FAVORITE_RATINGS) else [],
        "connected": SteamAccount.objects.filter(user=user).exists(),
        "recorded": len(minutes),
        "playtime": _duration(sum(minutes)) if minutes else None,
        "most_played": [(game.name, _duration(game.playtime_minutes)) for game in top],
    }
