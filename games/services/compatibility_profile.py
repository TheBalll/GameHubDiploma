from dataclasses import dataclass

from django.db.models import F
from django.utils import timezone

from games.models import Game, IgdbGameMetadata, LibraryEntry, Review, SteamOwnedGame, SteamProduct

from .catalog_identity import confirmed_steam_igdb_links
from .preference_profile import _feature_ids
from .steam_igdb_mapping import _is_positive_id
from .steam_products import FULL_GAME_SOURCES, load_steam_products, non_game_product_type, product_type_is_fresh


@dataclass
class CompatibilityGame:
    catalog: Game | None = None
    title: str = ""
    saved: bool = False
    owned: bool = False
    status: str | None = None
    rating: int | None = None
    playtime: int | None = None
    genres: tuple[int, ...] = ()
    themes: tuple[int, ...] = ()
    game_modes: tuple[int, ...] = ()


def _full_game(product, now):
    return (
        product and product.product_type == SteamProduct.Type.GAME and product.source in FULL_GAME_SOURCES
        and product.source_type.casefold() == "game" and product_type_is_fresh(product, now)
    )


def _catalog_identity(game, full_games, aliases):
    if _is_positive_id(game.igdb_id):
        return "igdb", game.igdb_id
    if _is_positive_id(game.steam_id):
        if game.steam_id not in full_games:
            return None
        if igdb_id := aliases.get(game.steam_id):
            return "igdb", igdb_id
        return "steam", game.steam_id
    return "gamehub", game.pk


def _catalog_card(signal, candidate):
    current = signal.catalog
    if current is None or (not candidate.igdb_id, candidate.pk) < (not current.igdb_id, current.pk):
        signal.catalog = candidate


def build_compatibility_profiles(first_id, second_id, *, with_metadata=True):
    """Load both profiles from the same canonical evidence, without calling providers."""
    user_ids = (first_id, second_id)
    library = list(LibraryEntry.objects.filter(user_id__in=user_ids)
                   .order_by(F("added_at").desc(nulls_last=True), "-pk").values_list("user_id", "game_id", "status"))
    reviews = list(Review.objects.filter(user_id__in=user_ids)
                   .order_by("-created_at", "-pk").values_list("user_id", "game_id", "rating"))
    owned = list(SteamOwnedGame.objects.filter(steam_account__user_id__in=user_ids, steam_app_id__gt=0)
                 .values_list("steam_account__user_id", "steam_app_id", "name", "playtime_minutes"))
    game_cards = Game.objects.only("id", "igdb_id", "steam_id", "title", "background_image")
    catalog = game_cards.in_bulk({game_id for _, game_id, _ in library} | {game_id for _, game_id, _ in reviews})
    products = load_steam_products(
        {app_id for _, app_id, _, _ in owned} | {game.steam_id for game in catalog.values() if game.steam_id},
    )
    now = timezone.now()
    full_games = {app_id for app_id, product in products.items() if _full_game(product, now)}
    by_steam = game_cards.in_bulk(full_games, field_name="steam_id")
    aliases = confirmed_steam_igdb_links(full_games)
    by_igdb = game_cards.in_bulk(set(aliases.values()), field_name="igdb_id")
    # An alias may not override a different, explicit Steam ID on a catalog game.
    aliases = {
        app_id: igdb_id for app_id, igdb_id in aliases.items()
        if igdb_id not in by_igdb or by_igdb[igdb_id].steam_id in (None, app_id)
    }

    identities = {
        game_id: _catalog_identity(game, full_games, aliases) for game_id, game in catalog.items()
        if not non_game_product_type(products.get(game.steam_id))
    }
    profiles = {user_id: {} for user_id in user_ids}
    for user_id, game_id, status in library:
        if key := identities.get(game_id):
            item = profiles[user_id].setdefault(key, CompatibilityGame())
            _catalog_card(item, catalog[game_id])
            if not item.saved:
                item.saved = True
                item.status = status

    for user_id, game_id, rating in reviews:
        if (key := identities.get(game_id)) and type(rating) is int and 1 <= rating <= 10:
            item = profiles[user_id].setdefault(key, CompatibilityGame())
            _catalog_card(item, catalog[game_id])
            if item.rating is None:
                item.rating = rating

    for user_id, app_id, title, minutes in owned:
        if app_id not in full_games:
            continue
        exact = by_steam.get(app_id)
        if exact:
            key = _catalog_identity(exact, full_games, aliases)
        elif igdb_id := aliases.get(app_id):
            key = "igdb", igdb_id
        else:
            key = "steam", app_id
        item = profiles[user_id].setdefault(key, CompatibilityGame())
        item.owned = True
        item.title = title
        if card := exact or by_igdb.get(aliases.get(app_id)):
            _catalog_card(item, card)
        if type(minutes) is int and minutes >= 0:
            item.playtime = max(minutes, item.playtime) if item.playtime is not None else minutes

    if with_metadata:
        metadata = IgdbGameMetadata.objects.only("genres", "themes", "game_modes").in_bulk({
            igdb_id for items in profiles.values() for kind, igdb_id in items if kind == "igdb"
        })
        for items in profiles.values():
            for (kind, igdb_id), item in items.items():
                if kind == "igdb":
                    record = metadata.get(igdb_id)
                    item.genres = _feature_ids(record, "genres")
                    item.themes = _feature_ids(record, "themes")
                    item.game_modes = _feature_ids(record, "game_modes")
    return profiles[first_id], profiles[second_id]
