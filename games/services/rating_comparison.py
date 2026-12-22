"""Opt-in comparison of friends' public reviews, independent of Steam sharing."""
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from games.community_models import Community
from games.models import CompatibilityBlock, RatingPermission, Review
from .community_catalog import eligible_games
from .compatibility_access import accepted_friendship


def available_pair(user_id, friend_id):
    if user_id == friend_id or not 0 < friend_id < 2**63:
        return None
    pair = accepted_friendship(user_id, friend_id)
    if not pair or CompatibilityBlock.objects.filter(
        Q(blocker_id=user_id, blocked_id=friend_id) | Q(blocker_id=friend_id, blocked_id=user_id)
    ).exists():
        return None
    return pair


def set_permission(user_id, friend_id, data):
    pair = available_pair(user_id, friend_id)
    if not pair or data.get("friendship") != str(pair.pk):
        raise Http404
    if data.get("choice") == "allow":
        RatingPermission.objects.get_or_create(friendship=pair, user_id=user_id)
    elif data.get("choice") == "withdraw":
        RatingPermission.objects.filter(friendship=pair, user_id=user_id).delete()
    else:
        raise Http404


def comparison(user_id, friend_id):
    pair = available_pair(user_id, friend_id)
    if not pair:
        return None
    permissions = set(pair.rating_permissions.values_list("user_id", flat=True))
    result = {"pair": pair.pk, "mine": user_id in permissions, "mutual": False}
    if not {user_id, friend_id}.issubset(permissions):
        return result

    # Compare identical catalog records only. Do not infer identity from titles.
    games = eligible_games().exclude(pk__in=Community.objects.filter(
        is_active=False, game_id__isnull=False,
    ).values("game_id"))
    reviews = Review.objects.filter(user_id__in=[user_id, friend_id], game__in=games,
                                    created_at__lte=timezone.now(), rating__gte=7)
    ratings = {}
    for pk, title, reviewer, score in reviews.values_list("game_id", "game__title", "user_id", "rating"):
        ratings.setdefault((pk, title), {})[reviewer] = score
    shared = [{"pk": pk, "title": title, "mine": scores[user_id], "theirs": scores[friend_id]}
              for (pk, title), scores in ratings.items() if user_id in scores and friend_id in scores]
    shared.sort(key=lambda game: (-(game["mine"] + game["theirs"]), game["title"].casefold(), game["pk"]))
    result.update(mutual=True, games=shared)
    return result
