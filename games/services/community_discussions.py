from games.community_models import CommunityPost, Moderation
from games.models import SteamIgdbIdentity

from .community_catalog import canonical_games, eligible_games


def discussion_game_ids(game):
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


def related_discussions(game):
    return list(CommunityPost.objects.filter(
        game_id__in=discussion_game_ids(game), community__is_active=True,
        moderation_status=Moderation.APPROVED, removed_at__isnull=True,
    ).select_related("community").order_by("-created_at", "-pk")[:6])
