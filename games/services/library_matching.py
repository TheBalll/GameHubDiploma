"""Shared Steam-to-library matching for library cards and private statistics."""

from collections import Counter

from .steam_products import non_game_product_type, steam_catalog_link_matches


def _title_key(title):
    return "".join(char for char in (title or "").casefold() if char.isalnum())


def library_matches(library, owned, products):
    """Return valid Steam catalog links and matched personal GameHub IDs by AppID."""
    games = {entry.game_id: entry.game for entry in library}
    by_app = {game.steam_id: game.pk for game in games.values() if game.steam_id}
    by_title = {}
    for game in games.values():
        key = _title_key(game.title)
        by_title[key] = None if key in by_title else game

    steam_titles = Counter(_title_key(entry.name) for entry in owned)
    links = Counter(entry.game_id for entry in owned if entry.game_id)
    catalog = {}
    matches = {}

    # Reserve AppIDs and unambiguous links before falling back to an exact title.
    for entry in owned:
        app = entry.steam_app_id
        game = entry.game
        if not steam_catalog_link_matches(game, app, exact_required=non_game_product_type(products.get(app))) or (
            game.steam_id is None and links[game.pk] > 1
        ):
            game = None
        catalog[app] = game
        if app in by_app:
            matches[app] = by_app[app]
        elif game and game.pk in games:
            matches[app] = game.pk

    reserved = set(matches.values())
    for entry in owned:
        app = entry.steam_app_id
        if app in matches or entry.game_id is not None or non_game_product_type(products.get(app)):
            continue
        key = _title_key(entry.name)
        game = by_title.get(key)
        if key and steam_titles[key] == 1 and game and game.steam_id is None and game.pk not in reserved:
            matches[app] = game.pk
    return catalog, matches
