"""Read Game Details metadata from the local catalog."""

from games.models import Game, IgdbFeatureName, IgdbGameMetadata

from .teammate_builder import valid_ids


def game_genre_names(genre):
    labels = (label.strip() for label in (genre or "").split(","))
    return list(dict.fromkeys(label for label in labels if label and label.casefold() not in {"unknown", "steam game"}))


def game_overview(game):
    """Read the selected catalog record and its locally known feature names."""
    facts = IgdbGameMetadata.objects.filter(pk=game.igdb_id).first() if game.igdb_id else None
    context = {"game": game, "facts": facts, "game_genres": game_genre_names(game.genre)}
    if facts:
        for kind in ("themes", "game_modes"):
            ids = valid_ids(getattr(facts, kind))
            names = dict(IgdbFeatureName.objects.filter(kind=kind, igdb_id__in=ids).values_list("igdb_id", "name"))
            context[kind] = [names[key] for key in ids if key in names]
    return context


def similar_catalog_games(game, facts):
    if facts is None:
        return []
    keys = list(dict.fromkeys(valid_ids(facts.similar_games)))
    matches = Game.objects.exclude(pk=game.pk).only(
        "title", "igdb_id", "background_image", "genre", "release_year"
    ).in_bulk(keys, field_name="igdb_id")
    return [matches[key] for key in keys if key in matches][:6]
