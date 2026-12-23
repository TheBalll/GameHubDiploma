"""Private participation in supervised community examples."""
from django.db.models import Exists, F, OuterRef
from django.shortcuts import get_object_or_404
from django.utils import timezone

from games.community_models import ActivityParticipation, CommunityEvent, CommunityMembership, Moderation
from .community_actions import StaleSubmission, membership_for
from .group_discussions import key

ACTIONS = ("join_activity", "leave_activity")


def upcoming_activities(game_ids, user):
    events = CommunityEvent.objects.filter(
        community__is_active=True, community__game_id=F("game_id"),
        game_id__in=game_ids, removed_at=None, moderation_status=Moderation.APPROVED,
        event_status=CommunityEvent.State.SCHEDULED, scheduled_at__gt=timezone.now(),
    ).select_related("game").order_by("scheduled_at", "pk")
    return with_choices(events, user)


def with_choices(events, user):
    return events.annotate(
        can_participate=Exists(CommunityMembership.objects.filter(
            community_id=OuterRef("community_id"), user=user,
        )),
        participating=Exists(ActivityParticipation.objects.filter(
            event_id=OuterRef("pk"), membership__user=user,
            membership__community_id=OuterRef("community_id"),
        )),
    )


def choose_activity(row, game, user, data):
    membership = membership_for(row, user.pk, required=True)
    event = get_object_or_404(
        CommunityEvent, pk=key(data, "event_id"), community=row, game=game,
        removed_at=None, moderation_status=Moderation.APPROVED,
        supervision__in=CommunityEvent.Supervision.values,
    )
    if (event.event_status != CommunityEvent.State.SCHEDULED or event.scheduled_at <= timezone.now()
            or data.get("revision") != event.updated_at.isoformat()):
        raise StaleSubmission("Activity changed. Refresh and retry.")
    if data["action"] == "join_activity":
        ActivityParticipation.objects.get_or_create(membership=membership, event=event)
        return "Joined."
    ActivityParticipation.objects.filter(membership=membership, event=event).delete()
    return "Left."
