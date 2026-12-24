"""Public group summaries for the signed-in local catalog."""
from datetime import timedelta

from django.db.models import Count, F, Max, Q
from django.urls import reverse
from django.utils import timezone

from games.community_models import Community, CommunityMembership, CommunityPost, Moderation
from .activity_choice import upcoming_activities
from .community_access import local_game_access, visible_game_cover
from .community_catalog import canonical_games, eligible_games
from .game_communities import game_community_url


def published_posts(ids, now):
    return CommunityPost.objects.filter(
        game_id__in=ids, community__game_id=F("game_id"), community__is_active=True,
        moderation_status=Moderation.APPROVED, removed_at=None, created_at__lte=now,
    )


def community_overview(games, viewer=None):
    """Count only public discussions, including when a moderator views a page."""
    ids = [game.pk for game in games]
    counts = {"total": Count("pk")}
    if viewer is not None:
        counts["joined"] = Count("pk", filter=Q(user=viewer))
    members = {
        row["community__game_id"]: row for row in CommunityMembership.objects.filter(
            community__game_id__in=ids, community__is_active=True,
        ).values("community__game_id").annotate(**counts)
    }
    now = timezone.now()
    activity = {item["game_id"]: item for item in published_posts(ids, now).values("game_id").annotate(
        total=Count("pk"), latest=Max("created_at"),
        recent=Count("pk", filter=Q(created_at__gte=now - timedelta(days=7))),
    )}
    for game in games:
        stats = members.get(game.pk, {})
        game.member_count = stats.get("total", 0)
        if viewer is not None:
            game.viewer_joined = bool(stats.get("joined"))
        game.activity = activity.get(game.pk, {"total": 0, "recent": 0})
        game.banner = visible_game_cover(game.background_image, False)


def group_targets(request, ids):
    if not ids or not local_game_access(request):
        return {}
    matches = canonical_games(eligible_games().filter(pk__in=ids).only(
        "pk", "title", "steam_id", "igdb_id", "background_image",
    ))
    hidden = set(Community.objects.filter(
        game_id__in={g.pk for g, _ in matches.values()}, is_active=False,
    ).values_list("game_id", flat=True))
    return {pk: g for pk, (g, _) in matches.items() if g.title.strip() and g.pk not in hidden}


def summaries(request, ids):
    targets = group_targets(request, ids)
    if not targets:
        return {}
    unique = {g.pk: g for g in targets.values()}
    community_overview(unique.values(), viewer=request.user)
    return {pk: {
        "game_id": g.pk, "url": reverse("game_group", args=[g.pk]), "members": unique[g.pk].member_count,
        "joined": unique[g.pk].viewer_joined, "recent": unique[g.pk].activity["recent"],
    } for pk, g in targets.items()}


def catalog_page(request, page):
    rows = list(page.object_list)
    groups = summaries(request, [game.pk for game in rows])
    for game in rows:
        game.group_preview = groups.get(game.pk)
    page.object_list = rows
    return page


def detail_links(request, game):
    if not local_game_access(request):
        return {"game_community_url": game_community_url(request, game)}
    info = summaries(request, [game.pk]).get(game.pk)
    if not info:
        return {}
    ids = [info["game_id"]]
    info["threads"] = list(published_posts(ids, timezone.now()).order_by(
        "-created_at", "-pk",
    ).values("pk", "title")[:2])
    info["next"] = upcoming_activities(ids, request.user).first()
    return {"game_community_url": info["url"], "group_preview": info}
