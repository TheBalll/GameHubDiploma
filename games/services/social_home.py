"""Home cards for signed-in players in the local community experience."""
from dataclasses import dataclass
from datetime import timedelta

from django.db.models import Count, Exists, F, OuterRef, Q, Window
from django.db.models.functions import RowNumber, Trim
from django.utils import timezone

from games.community_models import Community, CommunityMembership, CommunityPostLike, LeadershipNotice, Moderation
from games.models import RatingPermission, Review
from .community_pulse import ActivityPreference, preferences, recommended
from .community_preview import published_posts
from .rating_comparison import eligible_friendships
from games.community_models import ActivityParticipation, ActivityRecap, CommunityEvent, PulseIdea, PulseVote
from .preference_profile import build_user_preference_profile
from .activity_choice import upcoming_activities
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
    friends = eligible_friendships(user.pk)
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


def home_candidates(source, profile, hidden):
    # Unspecialized games with identical genres tie. Only four can appear on Home.
    # Retain all communities, user signals and possible Steam aliases separately.
    marked = Q(pk__in=Community.objects.exclude(game=None).values("game_id")) | Q(steam_id__isnull=False)
    marked |= Q(pk__in={pk for item in profile.games for pk in item.gamehub_ids})
    marked |= Q(igdb_id__in={item.identity[1] for item in profile.games if item.identity[0] == "igdb"})
    source = source.exclude(pk__in=Community.objects.filter(is_active=False, game__isnull=False).values("game_id"))
    ordinary = source.exclude(marked).exclude(pk__in=hidden).alias(name_trim=Trim("title")).exclude(name_trim="")
    first = ordinary.annotate(position=Window(RowNumber(), partition_by=["genre"], order_by=["title", "pk"]))
    labels = source.filter(marked | Q(pk__in=first.filter(position__lte=4).values("pk")))
    fields = labels.order_by("title", "pk").values_list("pk", "title", "genre", "steam_id", "igdb_id")
    return [_Candidate(*row) for row in fields.iterator()]


def active_polls(memberships, games):
    options = PulseVote.objects.filter(
        membership__community__game_id__in=memberships, membership__user__is_active=True,
    ).values("membership__community__game_id", "idea").annotate(total=Count("pk")).order_by(
        "-total", "membership__community__game_id", "idea",
    )
    leaders = {}
    for option in options:
        pk = option["membership__community__game_id"]
        leaders.setdefault(pk, (games[pk], PulseIdea(option["idea"]).label, option["total"]))
        if len(leaders) == 3:
            break
    return list(leaders.values())


def social_home(request):
    if not local_game_access(request) or not {LeadershipNotice._meta.db_table, ActivityParticipation._meta.db_table, ActivityPreference._meta.db_table}.issubset(community_tables("default")):
        return None
    user = request.user
    source = eligible_games()
    hidden_picks = set(request.session.get(hidden_key(user), []))
    profile = build_user_preference_profile(user)
    catalog = home_candidates(source, profile, hidden_picks)
    entries = canonical_games(catalog).values()
    games = {g.pk: g for g, _ in entries if g.title.strip()}
    # The activity and friend feeds must also include games outside the shortlist.
    omitted = [game.pk for game in catalog if game.pk not in games]
    visible_ids = source.exclude(pk__in=omitted).exclude(
        pk__in=Community.objects.filter(is_active=False, game__isnull=False).values("game_id"),
    ).alias(name_trim=Trim("title")).exclude(name_trim="").order_by().values("pk")
    member_ids = CommunityMembership.objects.filter(
        user=user, community__is_active=True, community__game__isnull=False,
    ).order_by("-pk").values_list("community__game_id", flat=True)
    joined = [pk for pk in member_ids if pk in games]
    memberships = set(joined)
    ranked = suggest_groups(user, games.values(), memberships, {g.pk: i for g, i in entries},
                            limit=4, hidden=hidden_picks, picks_only=True, profile=profile)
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
    posts = published_posts(memberships, now).order_by("-created_at", "-pk")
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
    prefs = preferences(user)
    upcoming = upcoming_activities(visible_ids, user)
    next_up = upcoming.filter(participating=True).first()
    events = recommended(upcoming, prefs, user).order_by(
        "-participating", "-city_match", "-can_participate", "-preferred_game", "scheduled_at", "pk",
    )
    recaps = ActivityRecap.objects.filter(
        discussion__in=posts.exclude(pk__in=latest), activity__community_id=F("discussion__community_id"),
        activity__game_id=F("discussion__game_id"), activity__removed_at=None,
        activity__moderation_status=Moderation.APPROVED, activity__scheduled_at__lte=now,
    ).exclude(activity__event_status=CommunityEvent.State.CANCELLED).select_related(
        "discussion", "activity__game",
    ).order_by("-discussion__created_at", "-pk")[:2]
    return {
        "polls": active_polls(memberships, games), "recaps": list(recaps), "next_up": next_up,
        "minute_ago": now - timedelta(minutes=1),
        "mine": [games[pk] for pk in joined[:4]], "count": len(joined),
        "groups": [games[pk] for pk in joined], "posts": list(feed), "recent": posts.filter(created_at__gte=now - timedelta(days=7)).count(),
        "preferences": prefs, "events": list(events[:3]), "picks": picks, "has_hidden": bool(hidden_picks), "friends": friend_activity(user, visible_ids),
    }
