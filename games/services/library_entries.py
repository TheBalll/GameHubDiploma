from django.utils import timezone

from games.models import Game, LibraryEntry, SteamOwnedGame

from .catalog_identity import (
    catalog_alias_evidence, find_igdb_catalog_game, igdb_catalog_candidates, persist_igdb_catalog_game,
    resolve_igdb_catalog_game, write_catalog,
)
from .game_import import fetch_igdb_game_defaults


def _add_entry(user, game, *, steam_entry=None):
    if game is None:
        return None, False
    if steam_entry is not None:
        if game.steam_id != steam_entry.steam_app_id:
            return None, False
        if not SteamOwnedGame.objects.filter(
            pk=steam_entry.pk, steam_account__user=user, steam_app_id=game.steam_id,
        ).update(game=game):
            return None, False
    return LibraryEntry.objects.get_or_create(user=user, game=game)


def add_catalog_game(user, game_id, *, steam_entry=None):
    games = Game.objects.filter(pk=game_id)
    return write_catalog(lambda: _add_entry(user, games.select_for_update().first(), steam_entry=steam_entry))


def catalog_game_ids_for_igdb(igdb_ids):
    """Resolve direct IDs first, then the same confirmed aliases used when adding."""
    now = timezone.now()
    candidates = igdb_catalog_candidates(igdb_ids, now=now)
    evidence = catalog_alias_evidence(candidates, now=now)
    return {
        igdb_id: game.pk for igdb_id in candidates
        if (game := resolve_igdb_catalog_game(igdb_id, candidates, for_display=True, now=now, evidence=evidence)) is not None
    }


def add_igdb_game_to_library(user, igdb_id, *, steam_app_ids=()):
    game = find_igdb_catalog_game(igdb_id, steam_app_ids=steam_app_ids)

    def save(defaults=None):
        game, _ = persist_igdb_catalog_game(igdb_id, defaults, steam_app_ids=steam_app_ids)
        return _add_entry(user, game)

    if game:
        result = write_catalog(save)
        if result[0] is not None:
            return result
    defaults = fetch_igdb_game_defaults(igdb_id)
    return write_catalog(lambda: save(defaults))


def add_igdb_recommendation(user, igdb_id, *, steam_app_ids=()):
    return add_igdb_game_to_library(user, igdb_id, steam_app_ids=steam_app_ids)
