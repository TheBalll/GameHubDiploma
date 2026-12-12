from games.community_models import CommunityPost, Moderation

from .community_catalog import related_game_ids


def related_discussions(game):
    return list(CommunityPost.objects.filter(
        game_id__in=related_game_ids(game), community__is_active=True,
        moderation_status=Moderation.APPROVED, removed_at__isnull=True,
    ).select_related("community").order_by("-created_at", "-pk")[:6])
