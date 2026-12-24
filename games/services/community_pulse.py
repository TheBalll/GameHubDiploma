"""Member votes and supervised, fictional community activities."""
from django import forms
from django.core.exceptions import PermissionDenied
from django.db.models import Case, Count, Exists, OuterRef, Q, Value, When
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from games.community_models import (
    ActivityPreference, ActivityRecap, CommunityEvent, CommunityPost,
    Moderation, PulseDecision, PulseIdea, PulseVote,
)
from games.models import LibraryEntry, Review
from .community_actions import StaleSubmission, membership_for
from .group_discussions import key
from .group_events import InvalidEvent, validate_demo_text, change_event, published
from .leadership import current_role, Role, note_activity

THRESHOLD = 3
ACTIONS = ("pulse_vote", "pulse_publish", "start_recap")
PROMPTS = {
    PulseIdea.WORKSHOP: "Create a scene inspired by the game and explain one design choice.",
    PulseIdea.CHALLENGE: "Try a new strategy and share one lesson with the community.",
    PulseIdea.DISCUSSION: "Discuss one game mechanic you would redesign and why.",
}


class PreferenceForm(forms.ModelForm):
    class Meta:
        model = ActivityPreference
        fields = ["city", "in_person", "online"]
        labels = {"city": "Preferred event city", "online": "Online activities",
                  "in_person": "In-person examples"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["city"].choices = [("", "All cities"), *CommunityEvent.City.choices]

    def clean(self):
        data = super().clean()
        if not (data.get("online") or data.get("in_person")):
            raise forms.ValidationError("Choose at least one activity format.")
        return data


def preferences(user):
    return ActivityPreference.objects.filter(user=user).first() or ActivityPreference(user=user)


def recommended(events, prefs, user):
    # A preference affects discovery only. Never filter the user's own schedule.
    options = Q(pk__in=[])
    if prefs.online:
        options |= Q(supervision=CommunityEvent.Supervision.ONLINE)
    if prefs.in_person:
        options |= Q(city=prefs.city) if prefs.city else Q(supervision=CommunityEvent.Supervision.FACILITATED)
    library = LibraryEntry.objects.filter(user=user, game_id=OuterRef("game_id")).exclude(status="dropped")
    liked = Review.objects.filter(user=user, game_id=OuterRef("game_id"), rating__gte=7,
                                  created_at__lte=timezone.now())
    return events.filter(options).annotate(
        preferred_game=Exists(library) | Exists(liked),
        city_match=Case(When(city=prefs.city, then=Value(bool(prefs.city))), default=Value(False)),
    ).order_by("-city_match", "-can_participate", "-preferred_game", "scheduled_at", "pk")


def votes(row):
    return PulseVote.objects.filter(membership__community=row, membership__user__is_active=True)


def round_number(row):
    last = PulseDecision.objects.filter(community=row).order_by("-round_number").values_list("round_number", flat=True).first()
    return (last or 0) + 1


def poll(row, user):
    query = votes(row)
    counts = dict(query.values_list("idea").annotate(total=Count("pk")))
    selected = query.filter(membership__user=user).values_list("idea", flat=True).first()
    top = max(counts.values(), default=0)
    return {
        "round": round_number(row), "threshold": THRESHOLD,
        "options": [{"idea": value, "label": label, "prompt": PROMPTS[value], "count": counts.get(value, 0),
                     "chosen": value == selected,
                     "ready": top >= THRESHOLD and counts.get(value) == top}
                    for value, label in PulseIdea.choices],
        "cities": CommunityEvent.City.choices, "venues": CommunityEvent.Venue.choices,
    }


class RecapForm(forms.Form):
    summary = forms.CharField(max_length=600, validators=[validate_demo_text])


def recap(row, game, user, data):
    event = get_object_or_404(published(row, game), pk=key(data, "event_id"),
                              scheduled_at__lte=timezone.now(),
                              event_status__in=[CommunityEvent.State.SCHEDULED, CommunityEvent.State.COMPLETED])
    existing = ActivityRecap.objects.select_related("discussion").filter(activity=event).first()
    if existing and existing.discussion.removed_at:
        # A stale submit must never recreate a removed or moderated post.
        old = existing.discussion
        if (old.moderation_status != Moderation.APPROVED or old.community_id != row.pk
                or old.game_id != game.pk or key(data, "replace") != old.pk):
            raise Http404
    elif existing:
        return get_object_or_404(CommunityPost, pk=existing.discussion_id, community=row, game=game,
                                 moderation_status=Moderation.APPROVED, removed_at=None)
    form = RecapForm(data)
    if not form.is_valid():
        raise InvalidEvent(form)
    thread = CommunityPost.objects.create(
        community=row, game=game, author=user, title=("Recap · " + event.title)[:160],
        category=CommunityPost.Category.DISCUSSIONS, moderation_status=Moderation.APPROVED,
        content=form.cleaned_data["summary"],
    )
    if existing:
        existing.discussion = thread
        existing.save(update_fields=["discussion"])
    else:
        ActivityRecap.objects.create(activity=event, discussion=thread)
    note_activity(row, user)
    return thread


def apply_action(row, game, user, data):
    # Called under write_community, including the publication and vote reset.
    if data.get("owner") != str(user.pk):
        raise PermissionDenied
    member = membership_for(row, user.pk, required=True)
    if data["action"] == "start_recap":
        return recap(row, game, user, data)
    number = round_number(row)
    if data.get("round") != str(number):
        raise StaleSubmission("A new voting round has started. Please refresh.")
    idea = data.get("idea")
    if data["action"] == "pulse_vote":
        if idea == "withdraw":
            PulseVote.objects.filter(membership=member).delete()
            return "Vote withdrawn."
        if idea not in PulseIdea.values:
            raise StaleSubmission("Choose an available idea.")
        PulseVote.objects.update_or_create(membership=member, defaults={"idea": idea})
        return "Vote saved."
    if current_role(row, user) == Role.MEMBER:
        raise PermissionDenied
    option = next((o for o in poll(row, user)["options"] if o["idea"] == idea and o["ready"]), None)
    if not option:
        raise StaleSubmission("This idea no longer leads with enough votes.")
    challenge = idea == PulseIdea.CHALLENGE
    fields = {
        "action": "create_event", "compact": "1", "title": option["label"],
        "description": PROMPTS[idea], "kind": "challenge" if challenge else "event",
        "scheduled_at": data.get("scheduled_at", ""), "city": data.get("city", ""),
        "venue_type": data.get("venue_type", ""),
    }
    event = change_event(row, game, user, fields, return_event=True)
    PulseDecision.objects.create(community=row, round_number=number, idea=idea,
                                 votes=option["count"], activity=event)
    PulseVote.objects.filter(membership__community=row).delete()
    return "Activity published. A new voting round is open."
