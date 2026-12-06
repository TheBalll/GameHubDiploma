from dataclasses import dataclass

from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from games.models import Game, LibraryEntry, Review, SteamOwnedGame

from .catalog_identity import CatalogConflict, canonical_catalog_duplicates, require_catalog_link, write_catalog
from .steam_igdb_mapping import _is_positive_id


@dataclass(frozen=True)
class CatalogMerge:
    source_id: int
    target_id: int
    igdb_id: int
    app_id: int


@dataclass(frozen=True)
class MergePlan:
    pair: CatalogMerge
    library_entries: int = 0
    reviews: int = 0
    steam_entries: int = 0
    already_merged: bool = False


DEPENDENCIES = (LibraryEntry, Review, SteamOwnedGame)


def _plan(pair, *, apply):
    games = Game.objects.select_for_update() if apply else Game.objects.all()
    members = games.in_bulk((pair.source_id, pair.target_id))
    source, target = members.get(pair.source_id), members.get(pair.target_id)
    if target is None or target.igdb_id != pair.igdb_id:
        raise CatalogConflict(f"Game {pair.target_id} does not have the expected direct IGDB ID.")
    if source is None and target.steam_id == pair.app_id:
        return MergePlan(pair, already_merged=True)
    if source is None or source.steam_id != pair.app_id or source.igdb_id is not None or target.steam_id is not None:
        raise CatalogConflict(f"Games {pair.source_id} and {pair.target_id} do not have the expected source identities.")
    require_catalog_link(pair.igdb_id, pair.app_id)
    duplicates = canonical_catalog_duplicates([pair.igdb_id])
    if set(duplicates.get(pair.igdb_id, ())) != {pair.source_id, pair.target_id}:
        raise CatalogConflict(f"IGDB ID {pair.igdb_id} has an unexpected set of catalog records.")

    related = {(relation.related_model, relation.field.name) for relation in Game._meta.related_objects}
    if related != {(model, "game") for model in DEPENDENCIES}:
        raise CatalogConflict("The catalog has unhandled dependencies.")

    for model in (LibraryEntry, Review):
        target_users = model.objects.filter(game_id=target.pk).values("user_id")
        if model.objects.filter(game_id=source.pk, user_id__in=target_users).exists():
            raise CatalogConflict(f"Games {source.pk} and {target.pk} have overlapping {model.__name__} records.")
    if SteamOwnedGame.objects.filter(game_id__in=(source.pk, target.pk)).exclude(steam_app_id=pair.app_id).exists():
        raise CatalogConflict(f"Games {source.pk} and {target.pk} have incompatible Steam ownership links.")
    game_content_type_id = ContentType.objects.filter(app_label="games", model="game").values("pk")
    if LogEntry.objects.filter(content_type_id__in=game_content_type_id, object_id=str(source.pk)).exists():
        raise CatalogConflict(f"Game {source.pk} has admin history that needs review.")

    return MergePlan(pair, *(model.objects.filter(game_id=source.pk).count() for model in DEPENDENCIES))


def _merge(plan):
    pair = plan.pair
    expected_counts = (plan.library_entries, plan.reviews, plan.steam_entries)
    for model, expected in zip(DEPENDENCIES, expected_counts, strict=True):
        records = model.objects.filter(game_id=pair.source_id)
        if records.update(game_id=pair.target_id) != expected or records.exists():
            raise CatalogConflict(f"{model.__name__} dependencies changed during the merge.")

    # Release the unique AppID before assigning it to the retained game.
    Game.objects.filter(pk=pair.source_id).update(steam_id=None)
    Game.objects.filter(pk=pair.target_id).update(steam_id=pair.app_id)
    source = Game.objects.get(pk=pair.source_id)
    deleted, counts = source.delete()
    if deleted != 1 or counts.get(Game._meta.label) != 1:
        raise CatalogConflict("Deleting the source would remove unexpected records.")


def merge_catalog_games(pairs, *, apply=False):
    pairs = tuple(pairs)
    game_ids = [game_id for pair in pairs for game_id in (pair.source_id, pair.target_id)]
    if not pairs or len(set(game_ids)) != len(game_ids) or any(
        not _is_positive_id(value) for pair in pairs for value in (pair.source_id, pair.target_id, pair.igdb_id, pair.app_id)
    ):
        raise CatalogConflict("Supply distinct Game pairs with positive IDs.")

    def run():
        plans = [_plan(pair, apply=apply) for pair in pairs]
        if apply:
            for plan in plans:
                if not plan.already_merged:
                    _merge(plan)
        return plans

    if apply:
        return write_catalog(run)
    with transaction.atomic():
        return run()
