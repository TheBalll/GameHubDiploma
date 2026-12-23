"""Home cards for signed-in players in the local community experience."""
from dataclasses import dataclass
from datetime import timedelta

from django.db.models import Count, Exists, F, OuterRef, Q
from django.utils import timezone

from games.community_models import Community, CommunityEvent, CommunityMembership, CommunityPost, CommunityPostLike, LeadershipNotice, Moderation
from games.models import CompatibilityBlock, FriendRequest, RatingPermission, Review
from games.community_models import ActivityParticipation
from .activity_choice import with_choices
from .community_access import local_game_access
from .community_catalog import canonical_games, eligible_games
from .community_references import community_tables
from .group_suggestions import hidden_key, suggest_groups


@dataclass(slots=True)
class _Candidate:
    pk: int
    title: str
    genre: str
    steam_id: int | None
    igdb_id: int | None
    suggestion: str = ""
    upcoming_count: int = 0
    suggested_members: int = 0
    suggested_recent: int = 0


def friend_activity(user, games):
    links = FriendRequest.objects.filter(
        Q(sender=user) | Q(receiver=user), status=FriendRequest.Status.ACCEPTED,
        sender__is_active=True, receiver__is_active=True,
    )
    friends = {b if a == user.pk else a: pk for a, b, pk in
               links.values_list("sender_id", "receiver_id", "pk")}
    for a, b in CompatibilityBlock.objects.filter(
        Q(blocker=user) | Q(blocked=user)
    ).values_list("blocker_id", "blocked_id"):
        friends.pop(b if a == user.pk else a, None)
    if not friends:
        return []
    reviews = list(Review.objects.filter(
        user_id__in=friends.keys(), game_id__in=games, created_at__lte=timezone.now(),
    ).select_related("user", "game").order_by("-created_at", "-pk")[:3])
    liked = set(Review.objects.filter(
        user=user, rating__gte=7, created_at__lte=timezone.now(), game_id__in=[r.game_id for r in reviews],
    ).values_list("game_id", flat=True))
    permissions = {}
    for pair, owner in RatingPermission.objects.filter(
        friendship_id__in=[friends[r.user_id] for r in reviews],
    ).values_list("friendship_id", "user_id"):
        permissions.setdefault(pair, set()).add(owner)
    for review in reviews:
        grants = permissions.get(friends[review.user_id], set())
        review.mutual = {user.pk, review.user_id}.issubset(grants)
        # Legacy sharing preferences cannot override a friend's withdrawal.
        review.shared = review.mutual and review.rating >= 7 and review.game_id in liked
    return reviews


def social_home(request):
    if not local_game_access(request) or not {LeadershipNotice._meta.db_table, ActivityParticipation._meta.db_table}.issubset(community_tables("default")):
        return None
    user = request.user
    source = eligible_games()
    hidden = set(Community.objects.filter(is_active=False).values_list("game_id", flat=True))
    fields = source.order_by("title", "pk").values_list("pk", "title", "genre", "steam_id", "igdb_id")
    catalog = [_Candidate(*row) for row in fields.iterator()]
    entries = canonical_games(catalog).values()
    games = {g.pk: g for g, _ in entries if g.pk not in hidden and g.title.strip()}
    # Exclude only the exceptions instead of binding the entire catalog as SQL parameters.
    omitted = [game.pk for game in catalog if game.pk not in games]
    visible_ids = source.exclude(pk__in=omitted).order_by().values("pk")
    member_ids = CommunityMembership.objects.filter(
        user=user, community__is_active=True, community__game__isnull=False,
    ).order_by("-pk").values_list("community__game_id", flat=True)
    joined = [pk for pk in member_ids if pk in games]
    memberships = set(joined)
    hidden_picks = set(request.session.get(hidden_key(user), []))
    ranked = suggest_groups(user, games.values(), memberships, {g.pk: i for g, i in entries},
                            limit=4, hidden=hidden_picks, picks_only=True)
    # Fetch artwork and model instances only for the four visible recommendations.
    selected = source.in_bulk([item.pk for item in ranked])
    picks = []
    for item in ranked:
        game = selected.get(item.pk)
        if game is None:
            continue
        game.suggestion_cover = game.background_image
        game.suggestion = item.suggestion
        game.suggested_members = item.suggested_members
        game.suggested_recent = item.suggested_recent
        game.upcoming_count = item.upcoming_count
        picks.append(game)
    now = timezone.now()
    visible = dict(community__game_id=F("game_id"), community__is_active=True,
                   removed_at=None, moderation_status=Moderation.APPROVED)
    posts = CommunityPost.objects.filter(
        **visible, game_id__in=memberships, created_at__lte=now,
    ).select_related("game").order_by("-created_at", "-pk")
    latest = list(posts.values_list("pk", flat=True)[:3])
    feed = posts.filter(pk__in=latest).select_related("author__profile").defer(
        "author__password", "author__email", "author__profile__bio",
    ).annotate(
        liked=Exists(CommunityPostLike.objects.filter(post_id=OuterRef("pk"), user=user)),
        likes=Count("communitypostlike", distinct=True),
        replies=Count("communitycomment", distinct=True, filter=Q(
            communitycomment__removed_at=None, communitycomment__moderation_status=Moderation.APPROVED,
        )),
    )
    events = CommunityEvent.objects.filter(
        **visible, game_id__in=memberships or visible_ids, scheduled_at__gt=now,
        event_status=CommunityEvent.State.SCHEDULED,
    ).select_related("game").order_by("scheduled_at", "pk")
    return {
        "minute_ago": now - timedelta(minutes=1),
        "mine": [games[pk] for pk in joined[:4]], "count": len(joined),
        "groups": [games[pk] for pk in joined], "posts": list(feed), "recent": posts.filter(created_at__gte=now - timedelta(days=7)).count(),
        "events": list(with_choices(events, user)[:3]), "picks": picks, "has_hidden": bool(hidden_picks), "friends": friend_activity(user, visible_ids),
    }
