from itertools import batched
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.db import connection
from django.db.models import Exists, F, OuterRef, Q

from games.models import (
    CompatibilityBlock, CompatibilityConsent, CompatibilityReconsent, CompatibilityReport, FriendRequest, UserProfile,
)

from .database import serialized_write
from .community_access import demo_viewer as verified_viewer

Mode = UserProfile.CompatibilitySharingMode

class ComparisonUnavailable(Exception):
    """The pair is outside the demo or its relationship changed."""


def _isolated_database():
    name = str(connection.settings_dict["NAME"])
    if name == ":memory:" or (name.startswith("file:memorydb_") and "mode=memory" in name):
        return True
    try:
        original = settings.BASE_DIR / "db.sqlite3"
        return Path(name).is_file() and (not original.exists() or not Path(name).samefile(original))
    except OSError:
        return False


def demo_viewer(request):
    if getattr(settings, "COMMUNITY_DEMO", None) is not None and not verified_viewer(request):
        return False
    if (
        not settings.DEBUG
        or not request.user.is_authenticated
        or not request.user.is_active
        or request.user.pk not in settings.COMPATIBILITY_DEMO_USER_IDS
    ):
        return False
    if any(header in request.headers for header in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP")):
        return False
    host = urlsplit("//" + request.get_host()).hostname
    return (
        request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
        and host in {"localhost", "127.0.0.1", "::1"}
        and _isolated_database()
    )


def demo_pair(request, friend_id):
    allowed = (
        demo_viewer(request)
        and friend_id in settings.COMPATIBILITY_DEMO_USER_IDS
        and friend_id != request.user.pk
    )
    demo = getattr(settings, "COMMUNITY_DEMO", None)
    if not allowed or demo is None:
        return allowed
    account = demo.accounts.get(friend_id)
    return bool(account and UserProfile.objects.filter(
        user_id=friend_id, user__username=account.username, user__is_active=True,
    ).exists())


def _between(first, second, *, outgoing, incoming):
    return Q(**{outgoing: first, incoming: second}) | Q(**{outgoing: second, incoming: first})


def pair_requests(first, second):
    return FriendRequest.objects.filter(_between(first, second, outgoing="sender_id", incoming="receiver_id"))


def accepted_friendship(first, second):
    matches = list(pair_requests(first, second).filter(
        status=FriendRequest.Status.ACCEPTED, sender__is_active=True, receiver__is_active=True,
    ).order_by("pk")[:2])
    return matches[0] if len(matches) == 1 else None


def sharing_state(friendship, user_id):
    participants = {friendship.sender_id, friendship.receiver_id}
    unavailable = {"allowed": False, "own_consent": False, "own_block": False, "can_allow": False}
    if user_id not in participants or len(participants) != 2:
        return unavailable
    friend_id, = participants - {user_id}
    blocks = CompatibilityBlock.objects.filter(
        _between(user_id, friend_id, outgoing="blocker_id", incoming="blocked_id"),
    )
    consents = CompatibilityConsent.objects.filter(friendship_id=OuterRef("pk"))
    row = FriendRequest.objects.filter(
        pk=friendship.pk, sender_id=friendship.sender_id, receiver_id=friendship.receiver_id,
        status=FriendRequest.Status.ACCEPTED, sender__is_active=True, receiver__is_active=True,
    ).annotate(
        blocked=Exists(blocks),
        own_block=Exists(blocks.filter(blocker_id=user_id)),
        reconsent=Exists(_reconsent_pair(user_id, friend_id)),
        sender_granted=Exists(consents.filter(user_id=friendship.sender_id)),
        receiver_granted=Exists(consents.filter(user_id=friendship.receiver_id)),
    ).values(
        "blocked", "own_block", "reconsent", "sender_granted", "receiver_granted",
        "sender__profile__compatibility_sharing_mode", "receiver__profile__compatibility_sharing_mode",
    ).first()
    if row is None:
        return unavailable

    def permits(side):
        mode = row[f"{side}__profile__compatibility_sharing_mode"]
        if mode not in (Mode.FRIENDS, Mode.INDIVIDUAL):
            return False
        return (mode == Mode.FRIENDS and not row["reconsent"]) or row[f"{side}_granted"]

    side = "sender" if user_id == friendship.sender_id else "receiver"
    own_mode = row[f"{side}__profile__compatibility_sharing_mode"]
    requires_consent = own_mode == Mode.INDIVIDUAL or (own_mode == Mode.FRIENDS and row["reconsent"])
    return {
        "allowed": not row["blocked"] and permits("sender") and permits("receiver"),
        "own_consent": not row["blocked"] and requires_consent and row[f"{side}_granted"],
        "own_block": row["own_block"],
        "can_allow": not row["blocked"] and requires_consent,
    }


def _reconsent_keys(first, second):
    first, second = sorted((first, second))
    return {"first_user_id": first, "second_user_id": second}


def _reconsent_pair(first, second):
    return CompatibilityReconsent.objects.filter(**_reconsent_keys(first, second))


def _invalidate_pair(first, second):
    if _isolated_database():
        CompatibilityReconsent.objects.get_or_create(**_reconsent_keys(first, second))
    from games.models import RatingPermission
    RatingPermission.objects.filter(friendship_id__in=pair_requests(first, second).values("pk")).delete()
    CompatibilityConsent.objects.filter(friendship_id__in=pair_requests(first, second).values("pk")).delete()


def invalidate_changed_friendship(friendship):
    """Call inside the friendship write, before changing or deleting an accepted pair."""
    if friendship.status == FriendRequest.Status.ACCEPTED:
        _invalidate_pair(friendship.sender_id, friendship.receiver_id)
    else:
        friendship.rating_permissions.all().delete()
        friendship.compatibility_consents.all().delete()


def invalidate_deleted_friendships(queryset):
    pairs = queryset.filter(status=FriendRequest.Status.ACCEPTED).values_list("sender_id", "receiver_id")
    isolated = _isolated_database()
    for batch in batched(pairs.iterator(chunk_size=100), 100):
        if isolated:
            CompatibilityReconsent.objects.bulk_create(
                [CompatibilityReconsent(**_reconsent_keys(first, second)) for first, second in batch],
                ignore_conflicts=True,
            )
        matching = Q()
        for first, second in batch:
            matching |= _between(first, second, outgoing="sender_id", incoming="receiver_id")
        CompatibilityConsent.objects.filter(
            friendship_id__in=FriendRequest.objects.filter(matching).values("pk"),
        ).delete()


def write_friendship(operation):
    def lock():
        FriendRequest.objects.filter(pk__isnull=True).update(status=F("status"))

    return serialized_write(operation, lock)


def update_sharing_mode(user_id, mode):
    if mode not in Mode.values:
        raise ValueError("Invalid sharing mode.")

    def update():
        profile, _ = UserProfile.objects.get_or_create(user_id=user_id)
        previous = profile.compatibility_sharing_mode
        if (
            previous == Mode.PRIVATE or mode == Mode.PRIVATE
            or (previous == Mode.FRIENDS and mode == Mode.INDIVIDUAL)
        ):
            CompatibilityConsent.objects.filter(user_id=user_id).delete()
        if previous != mode:
            profile.compatibility_sharing_mode = mode
            profile.save(update_fields=["compatibility_sharing_mode"])

    write_friendship(update)


def change_sharing(user_id, friend_id, action, category=""):
    def change():
        friendship = accepted_friendship(user_id, friend_id)
        if friendship is None:
            raise ComparisonUnavailable

        if action == "allow":
            if not sharing_state(friendship, user_id)["can_allow"]:
                raise ComparisonUnavailable
            friendship.compatibility_consents.get_or_create(user_id=user_id)
        elif action == "withdraw":
            friendship.compatibility_consents.filter(user_id=user_id).delete()
        elif action == "block":
            CompatibilityBlock.objects.get_or_create(blocker_id=user_id, blocked_id=friend_id)
            _invalidate_pair(user_id, friend_id)
        elif action == "unblock":
            removed, _ = CompatibilityBlock.objects.filter(blocker_id=user_id, blocked_id=friend_id).delete()
            if removed:
                _invalidate_pair(user_id, friend_id)
        elif action == "report" and category in CompatibilityReport.Category.values:
            CompatibilityReport.objects.get_or_create(reporter_id=user_id, reported_id=friend_id, category=category)
        else:
            raise ValueError("Invalid sharing action.")

    write_friendship(change)
