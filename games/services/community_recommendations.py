from django.db.models import BooleanField, Q
from django.db.models.expressions import RawSQL

from games.models import IgdbFeatureName, IgdbGameMetadata, LibraryEntry, SteamIgdbIdentity

from .community_catalog import asset_path, canonical_games, eligible_games, library_entries_for_games, snapshot_ids


RECOMMENDATION_LIMIT = 6


def metadata_ids(values):
    if not isinstance(values, list):
        return set()
    return {value for value in values if type(value) is int and value > 0}


def matching_metadata(genre_ids):
    placeholders = ", ".join(["%s"] * len(genre_ids))
    # Phase G serves only SQLite. Match integer IDs from the local metadata array.
    shares_genre = RawSQL(
        f"EXISTS (SELECT 1 FROM json_each(games_igdbgamemetadata.genres) AS genre "
        f"WHERE genre.type = 'integer' AND genre.value IN ({placeholders}))",
        tuple(sorted(genre_ids)), output_field=BooleanField(),
    )
    return IgdbGameMetadata.objects.filter(shares_genre).values_list("igdb_id", "genres", "similar_games")


def ranked_community_games(community, *, published_genres=None):
    if not community.statistics_published_at:
        return None
    if published_genres is None:
        published_genres = dict(IgdbFeatureName.objects.filter(
            kind=IgdbFeatureName.Kind.GENRE, igdb_id__in=snapshot_ids(community, "genre_ids"),
        ).values_list("igdb_id", "name"))
    if not published_genres:
        return None

    popular_ids = snapshot_ids(community, "game_ids")
    popular = canonical_games(eligible_games().filter(pk__in=popular_ids))
    excluded_rows = set(popular_ids) | {game.pk for game, _ in popular.values()}
    popular_by_igdb = {igdb: game for game, igdb in popular.values() if igdb}
    related_by_popular = {
        igdb: metadata_ids(similar) for igdb, similar in IgdbGameMetadata.objects.filter(
            pk__in=popular_by_igdb,
        ).values_list("igdb_id", "similar_games")
    }
    metadata = {igdb: (metadata_ids(genres), metadata_ids(similar))
                for igdb, genres, similar in matching_metadata(published_genres).iterator()}
    candidates = metadata.keys() - popular_by_igdb.keys()
    if not candidates:
        return []

    aliases = SteamIgdbIdentity.objects.filter(
        status=SteamIgdbIdentity.Status.MATCHED, metadata_id__in=candidates,
    ).values("steam_app_id")
    games = eligible_games().filter(Q(igdb_id__in=candidates) | Q(igdb_id__isnull=True, steam_id__in=aliases))
    distinct = {}
    for game, igdb in canonical_games(games).values():
        if game.pk not in excluded_rows and igdb in candidates:
            distinct[igdb] = game

    rows = []
    for igdb, game in distinct.items():
        genres, similar = metadata[igdb]
        shared = sorted((published_genres[key] for key in genres & published_genres.keys()), key=str.casefold)
        related = sorted(
            (popular_game.title for key, popular_game in popular_by_igdb.items()
             if key in similar or igdb in related_by_popular.get(key, ())),
            key=str.casefold,
        )
        if shared:
            rows.append((game, shared, related[0] if related else ""))
    rows.sort(key=lambda row: (-len(row[1]), not row[2], row[0].title.casefold(), row[0].pk))
    return rows[:RECOMMENDATION_LIMIT]


def recommendations_context(community, user_id, published_genres):
    rows = ranked_community_games(community, published_genres={genre.igdb_id: genre.name for genre in published_genres})
    if not rows:
        return {"recommended_games": [], "recommendations_need_data": rows is None}

    entries = library_entries_for_games(user_id, (game for game, _, _ in rows))
    labels = dict(LibraryEntry.STATUS_CHOICES)
    return {
        "recommendations_need_data": False,
        "recommended_games": [
            {
                "game": game, "cover": asset_path(game.background_image), "genre_names": genres, "related_title": related,
                "library_status": labels.get(entries[game.pk].status) if game.pk in entries else None,
            }
            for game, genres, related in rows
        ],
    }
