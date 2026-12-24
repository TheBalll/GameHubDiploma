"""Leader-curated example activities for local game communities."""
from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from games.community_forms import EventForm, validate_demo_text
from games.community_models import CommunityEvent, Moderation
from .activity_choice import with_choices
from .community_actions import StaleSubmission
from .group_discussions import key
from .leadership import SOFIA, Role, RulesForm, claim, current_role, leader_id, leadership_context, note_activity

State = CommunityEvent.State


class InvalidEvent(Exception):
    def __init__(self, form):
        self.form = form
        super().__init__("Check the event details.")


class ActivityForm(EventForm):
    class Meta(EventForm.Meta):
        fields = [*EventForm.Meta.fields, "city", "venue_type"]

    game_id = None
    kind = forms.ChoiceField(choices=[("event", "Event"), ("challenge", "Challenge")], required=False)
    challenge_goal = forms.CharField(max_length=200, required=False, validators=[validate_demo_text])
    field_order = ["kind", "title", "challenge_goal", "category", "scheduled_at", "age_category", "supervision", "description"]

    def __init__(self, *args, **kwargs):
        # The discussion form on the same page also has title and category fields.
        super().__init__(*args, auto_id="activity_%s", **kwargs)
        self.initial.update(category="video", age_category="all_ages", supervision="moderated_online")
        self.fields["supervision"].choices = [
            (CommunityEvent.Supervision.ONLINE, "Moderated online"),
            (CommunityEvent.Supervision.FACILITATED, "Facilitated session"),
        ]
        self.fields["description"].widget.attrs["rows"] = 3

    def clean(self):
        data = super().clean()
        if data.get("city") or data.get("venue_type"):
            if data.get("kind") == "challenge" or data.get("challenge_goal"):
                self.add_error("city", "Choose Event to use a sample venue.")
            elif not data.get("city"):
                self.add_error("city", "Select a city.")
            elif not data.get("venue_type"):
                self.add_error("venue_type", "Select a venue type.")
            else:
                data["supervision"] = CommunityEvent.Supervision.FACILITATED
        if data.get("kind") == "challenge" and not data.get("challenge_goal"):
            self.add_error("challenge_goal", "Describe the goal for players.")
        return data

    def clean_scheduled_at(self):
        date = self.cleaned_data["scheduled_at"]
        if date <= timezone.now():
            raise ValidationError("Choose a future date and time.")
        return date


class ClaimForm(ActivityForm):
    welcome = RulesForm.base_fields["welcome"]
    agree = forms.BooleanField(label="I will keep activities supervised and follow the community rules.")


def published(row, game):
    return CommunityEvent.objects.filter(
        community=row, game=game, removed_at=None, moderation_status=Moderation.APPROVED,
    )


def event_context(row, game, user, member, form=None):
    now = timezone.now()
    upcoming = Q(event_status=State.SCHEDULED, scheduled_at__gt=now)
    leader = leader_id(row)
    is_leader = bool(member and leader == user.pk)
    events = published(row, game).select_related("recap__discussion", "organizer", "pulse_decision") if row else CommunityEvent.objects.none()
    return {
        "upcoming_events": with_choices(events.filter(upcoming), user).order_by("scheduled_at", "pk"),
        "past_events": events.exclude(upcoming).order_by("-scheduled_at", "-pk"),
        "event_form": (form if isinstance(form, ActivityForm) else ActivityForm()) if is_leader else None,
        **leadership_context(row, user, member),
        "can_cancel": is_leader,
        "is_leader": is_leader,
        "has_leader": leader is not None,
    }


def change_event(row, game, user, data, *, return_event=False):
    # Recheck inside the serialized write, even for an already open form.
    action = data["action"]
    if not row or row.game_id != game.pk:
        raise PermissionDenied
    if action != "claim" and current_role(row, user) == Role.MEMBER:
        raise PermissionDenied
    if data["action"] == "cancel_event":
        event = get_object_or_404(published(row, game), pk=key(data, "event_id"))
        if (event.event_status != State.SCHEDULED or event.scheduled_at <= timezone.now()
                or data.get("revision") != event.updated_at.isoformat()):
            raise StaleSubmission("Event changed. Refresh and retry.")
        event.event_status = State.CANCELLED
        event.save(update_fields=["event_status", "updated_at"])
        note_activity(row, user)
        return "Activity cancelled."
    if action not in ("claim", "create_event"):
        raise PermissionDenied
    event = CommunityEvent(community=row, game=game, organizer=user, moderation_status=Moderation.APPROVED)
    if action == "create_event" and data.get("compact") == "1":
        data = data.copy()
        data.setdefault("category", "video")
        data.setdefault("age_category", "all_ages")
        data.setdefault("supervision", "moderated_online")
        if data.get("kind") == "challenge":
            data["challenge_goal"] = data.get("description", "").strip()
    with timezone.override(SOFIA):
        form = (ClaimForm if action == "claim" else ActivityForm)(data, instance=event)
        if not form.is_valid():
            raise InvalidEvent(form)
    if action == "claim":
        claim(row, user, form.cleaned_data["welcome"])
    if CommunityEvent.objects.filter(community=row, game=game, title__iexact=event.title,
                                     scheduled_at=event.scheduled_at, removed_at=None).exists():
        form.add_error("title", "An event with this title and time already exists.")
        raise InvalidEvent(form)
    if form.cleaned_data.get("kind") == "challenge":
        event.challenge_goal = form.cleaned_data["challenge_goal"]
    form.save()
    note_activity(row, user)
    if return_event:
        return event
    return "Welcome, Trial Leader!" if action == "claim" else "Activity published."
