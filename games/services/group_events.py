"""Staff-curated example activities for local game communities."""
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from games.community_forms import EventForm
from games.community_models import CommunityEvent, Moderation
from .community_actions import StaleSubmission, membership_for
from .group_discussions import key

SOFIA = ZoneInfo("Europe/Sofia")
State = CommunityEvent.State


class InvalidEvent(Exception):
    def __init__(self, form):
        self.form = form
        super().__init__("Check the event details.")


class ActivityForm(EventForm):
    game_id = None

    def clean_scheduled_at(self):
        date = self.cleaned_data["scheduled_at"]
        if date <= timezone.now():
            raise ValidationError("Choose a future date and time.")
        return date


def allowed(user, operation):
    return user.is_staff and user.has_perm(f"games.{operation}_communityevent")


def published(row, game):
    return CommunityEvent.objects.filter(
        community=row, game=game, removed_at=None, moderation_status=Moderation.APPROVED,
    )


def event_context(row, game, user, member, form=None):
    now = timezone.now()
    upcoming = Q(event_status=State.SCHEDULED, scheduled_at__gt=now)
    events = published(row, game) if row else CommunityEvent.objects.none()
    return {
        "upcoming_events": events.filter(upcoming).order_by("scheduled_at", "pk"),
        "past_events": events.exclude(upcoming).order_by("-scheduled_at", "-pk"),
        "event_form": (form or ActivityForm()) if member and allowed(user, "add") else None,
        "can_cancel": member and allowed(user, "change"),
    }


def change_event(row, game, user, data):
    membership_for(row, user.pk, required=True)
    if data["action"] == "cancel_event":
        if not allowed(user, "change"):
            raise PermissionDenied
        event = get_object_or_404(published(row, game), pk=key(data, "event_id"))
        if (event.event_status != State.SCHEDULED or event.scheduled_at <= timezone.now()
                or data.get("revision") != event.updated_at.isoformat()):
            raise StaleSubmission("Event changed. Refresh and retry.")
        event.event_status = State.CANCELLED
        event.save(update_fields=["event_status", "updated_at"])
        return "Event cancelled."
    if not allowed(user, "add"):
        raise PermissionDenied
    event = CommunityEvent(community=row, game=game, organizer=user, moderation_status=Moderation.APPROVED)
    with timezone.override(SOFIA):
        form = ActivityForm(data, instance=event)
        if not form.is_valid():
            raise InvalidEvent(form)
    if CommunityEvent.objects.filter(community=row, game=game, title__iexact=event.title,
                                     scheduled_at=event.scheduled_at, removed_at=None).exists():
        form.add_error("title", "An event with this title and time already exists.")
        raise InvalidEvent(form)
    form.save()
    return "Event published."
