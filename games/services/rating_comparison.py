"""Opt-in comparison of friends' public reviews, independent of Steam sharing."""
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from games.community_models import Community
from games.models import CompatibilityBlock, FriendRequest, RatingPermission, Review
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


def eligible_friendships(user_id):
    """Match available_pair in bulk. Skip self, blocked and ambiguous pairs."""
    pairs = FriendRequest.objects.filter(
        Q(sender_id=user_id) | Q(receiver_id=user_id),
        status=FriendRequest.Status.ACCEPTED, sender__is_active=True, receiver__is_active=True,
    ).values_list("pk", "sender_id", "receiver_id")
    unique = {}
    excluded = {user_id}
    for key, sender, receiver in pairs:
        friend = receiver if sender == user_id else sender
        if friend in unique:
            excluded.add(friend)
        unique[friend] = key
    if not unique:
        return {}
    for a, b in CompatibilityBlock.objects.filter(
        Q(blocker_id=user_id) | Q(blocked_id=user_id)
    ).values_list("blocker_id", "blocked_id"):
        excluded.update((a, b))
    return {friend: key for friend, key in unique.items() if friend not in excluded}


def comparison_grants(user_id, friends=None):
    allowed = set(RatingPermission.objects.filter(user_id=user_id).values_list("friendship_id", flat=True))
    if not allowed:
        return []
    pairs = {friend: key for friend, key in eligible_friendships(user_id).items() if key in allowed}
    consents = set(RatingPermission.objects.filter(
        friendship_id__in=pairs.values(),
    ).values_list("friendship_id", "user_id"))
    if friends is None:
        friends = get_user_model().objects.filter(pk__in=pairs.keys(), is_active=True)
    return sorted(
        ((friend, pairs[friend.pk], (pairs[friend.pk], friend.pk) in consents) for friend in friends if friend.pk in pairs),
        key=lambda row: row[0].username.casefold(),
    )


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
