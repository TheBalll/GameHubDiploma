from collections import Counter
from dataclasses import dataclass
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, F, OuterRef
from django.http import Http404
from django.utils import timezone

from games.community_forms import validate_demo_text
from games.community_models import Community, Moderation
from games.teammate_models import (
    ACTIVE_PARTICIPATION, ListingState, ParticipationState, TeamListing, TeamParticipation, TeamPosition,
)
from games.teammate_options import MAX_TEAM_SIZE, MIN_TEAM_SIZE, ROLES

from .community_access import approved_account
from .community_actions import InvalidInput, StaleSubmission, canonical_selection
from .database import serialized_write
from .teammate_access import require_teammate_account


@dataclass(frozen=True)
class ListingDraft:
    game_id: int
    title: str
    description: str
    objective: str
    mode: str
    playstyle: str
    owner_role: str
    community_id: int | None = None


def write_team(user, operation):
    demo = require_teammate_account(user)

    def lock():
        # Acquire the SQLite write lock before reading any listing or position.
        TeamListing.objects.filter(pk__isnull=True).update(lifecycle=F("lifecycle"))

    def run():
        # A request can wait for the lock while the account changes.
        current = get_user_model().objects.filter(pk=user.pk).first()
        if current is None or not approved_account(current, demo):
            raise PermissionDenied
        return operation(demo)

    return serialized_write(run, lock)


def _submission_id(value):
    try:
        return UUID(str(value))
    except ValueError as error:
        raise InvalidInput("Reload the form and submit it again.") from error


def _owned_team(team_id, user):
    team = TeamListing.objects.filter(pk=team_id, owner=user).first()
    if team is None:
        raise Http404
    return team


def check_revision(team, revision):
    if team.updated_at != revision:
        raise StaleSubmission("This listing has changed. Reload it to see the latest details.")


def configured_positions():
    occupied = TeamParticipation.objects.filter(position=OuterRef("pk"), status=ParticipationState.ACCEPTED)
    return TeamPosition.objects.filter(retired_at__isnull=True).annotate(occupied=Exists(occupied))


def active_positions(team):
    return configured_positions().filter(team=team)


def validate_positions(role_counts):
    if any(role not in ROLES or type(count) is not int or count < 1 for role, count in role_counts.items()):
        raise InvalidInput("Choose a role and enter at least one place for each role.")
    if not MIN_TEAM_SIZE <= 1 + sum(role_counts.values()) <= MAX_TEAM_SIZE:
        raise InvalidInput(f"Choose a team size from {MIN_TEAM_SIZE} to {MAX_TEAM_SIZE}, including the organizer.")


def _replace_positions(team, role_counts, previous):
    needed = Counter(role_counts)
    occupied_counts = Counter(slot.role for slot in previous if slot.occupied)
    if occupied_counts - needed:
        raise InvalidInput("Keep enough places for the roles already taken by your teammates.")
    retained_numbers = set()
    retired = []
    # Keep occupied places first, followed by any empty places still needed.
    for slot in previous:
        if needed[slot.role] > 0:
            needed[slot.role] -= 1
            retained_numbers.add(slot.number)
        else:
            retired.append(slot.pk)
    if retired:
        TeamPosition.objects.filter(pk__in=retired).update(retired_at=timezone.now())
    numbers = (number for number in range(1, MAX_TEAM_SIZE) if number not in retained_numbers)
    TeamPosition.objects.bulk_create([
        TeamPosition(team=team, number=next(numbers), role=role) for role in needed.elements()
    ])


def _save_listing(team, draft, role_counts):
    validate_positions(role_counts)
    game = team.game if team.pk and draft.game_id == team.game_id else canonical_selection(draft.game_id)
    if draft.community_id and not Community.objects.filter(pk=draft.community_id, is_active=True).exists():
        raise InvalidInput("Choose an active demo community or leave the community field empty.")
    if team.pk and game.pk != team.game_id and team.participations.exists():
        raise InvalidInput("This team already has participation history. Create a new listing for a different game.")
    values = {
        "game_id": game.pk, "community_id": draft.community_id, "title": draft.title.strip(),
        "description": draft.description.strip(), "objective": draft.objective, "mode": draft.mode,
        "playstyle": draft.playstyle, "owner_role": draft.owner_role,
    }
    previous = list(active_positions(team).order_by("-occupied", "number")) if team.pk else []
    roles_changed = Counter(slot.role for slot in previous) != role_counts
    if team.pk and not roles_changed and all(getattr(team, field) == value for field, value in values.items()):
        return team
    for field in ("title", "description"):
        validate_demo_text(values[field])
    for field, value in values.items():
        setattr(team, field, value)
    team.moderation_status = Moderation.PENDING
    team.full_clean(validate_unique=False, validate_constraints=False)
    team.save()
    if roles_changed:
        _replace_positions(team, role_counts, previous)
    cancel_pending(team)
    return team


def create_listing(user, draft, role_counts, submission_id):
    def save(_demo):
        key = _submission_id(submission_id)
        existing = TeamListing.objects.filter(submission_id=key).first()
        if existing:
            if existing.owner_id != user.pk:
                raise Http404
            return existing
        return _save_listing(TeamListing(owner=user, submission_id=key), draft, role_counts)

    return write_team(user, save)


def edit_listing(user, team_id, draft, role_counts, revision):
    def save(_demo):
        team = _owned_team(team_id, user)
        check_revision(team, revision)
        if team.lifecycle == ListingState.ARCHIVED:
            raise InvalidInput("This listing is archived. Create a new listing to recruit again.")
        return _save_listing(team, draft, role_counts)

    return write_team(user, save)


def cancel_pending(team):
    team.participations.filter(status=ParticipationState.PENDING).update(
        status=ParticipationState.CANCELLED, updated_at=timezone.now(),
    )


def change_listing_state(user, team_id, target_state, revision):
    def change(_demo):
        team = _owned_team(team_id, user)
        if team.lifecycle == target_state:
            return team
        check_revision(team, revision)
        if target_state not in ListingState.values or team.lifecycle == ListingState.ARCHIVED:
            raise InvalidInput("This listing cannot be reopened or changed from its current status.")
        if target_state == ListingState.OPEN:
            if team.community_id is not None and not team.community.is_active:
                raise InvalidInput("Choose an active community topic before reopening this listing.")
            if team.moderation_status != Moderation.APPROVED or not active_positions(team).filter(occupied=False).exists():
                raise InvalidInput("Reopen this team after the listing is approved and at least one place is free.")
        else:
            cancel_pending(team)
            if target_state == ListingState.ARCHIVED:
                team.participations.filter(status=ParticipationState.ACCEPTED).update(
                    status=ParticipationState.ENDED, updated_at=timezone.now(),
                )
        team.lifecycle = target_state
        team.save(update_fields=["lifecycle", "updated_at"])
        return team

    return write_team(user, change)


def takes_requests(team):
    return (team.lifecycle == ListingState.OPEN and team.moderation_status == Moderation.APPROVED
            and (team.community_id is None or team.community.is_active))


def submit_request(user, team_id, role, submission_id, revision):
    def submit(demo):
        key = _submission_id(submission_id)
        existing = TeamParticipation.objects.filter(submission_id=key).first()
        if existing:
            if existing.user_id != user.pk or existing.team_id != team_id:
                raise Http404
            return existing
        team = TeamListing.objects.select_related("owner", "community").filter(pk=team_id, owner_id__in=demo.accounts).first()
        if team is None or not takes_requests(team) or not approved_account(team.owner, demo):
            raise Http404
        check_revision(team, revision)
        if team.owner_id == user.pk:
            raise InvalidInput("You already have the organizer's place on this team.")
        if team.participations.filter(user=user, status__in=ACTIVE_PARTICIPATION).exists():
            raise InvalidInput("You already have a request or a place on this team. Check My Teams for its status.")
        if role not in ROLES or not active_positions(team).filter(role=role, occupied=False).exists():
            raise InvalidInput("That role has no open places. Check the available roles and choose another one.")
        return TeamParticipation.objects.create(team=team, user=user, requested_role=role, submission_id=key)

    return write_team(user, submit)


PARTICIPATION_TRANSITIONS = {
    ParticipationState.ACCEPTED: ParticipationState.PENDING,
    ParticipationState.REJECTED: ParticipationState.PENDING,
    ParticipationState.CANCELLED: ParticipationState.PENDING,
    ParticipationState.LEFT: ParticipationState.ACCEPTED,
}


def change_participation(user, team_id, participation_id, target_state):
    def change(demo):
        entry = TeamParticipation.objects.select_related("team__community", "user").filter(pk=participation_id, team_id=team_id).first()
        if entry is None or target_state not in PARTICIPATION_TRANSITIONS:
            raise Http404
        owner_action = target_state in (ParticipationState.ACCEPTED, ParticipationState.REJECTED)
        authorized_id = entry.team.owner_id if owner_action else entry.user_id
        if user.pk != authorized_id:
            raise Http404
        if owner_action and not approved_account(entry.user, demo):
            raise InvalidInput("This demo participant is no longer available. Refresh the list of requests.")
        if entry.status == target_state:
            return entry
        if entry.status != PARTICIPATION_TRANSITIONS[target_state]:
            raise StaleSubmission("This request has already changed. Reload to see its current status.")
        if target_state == ParticipationState.ACCEPTED:
            if not takes_requests(entry.team) or entry.user_id == user.pk:
                raise InvalidInput("This request can no longer be accepted. Review the listing and the request.")
            position = active_positions(entry.team).filter(role=entry.requested_role, occupied=False).order_by("number").first()
            if position is None:
                raise StaleSubmission("The last place for this role was taken. Check the team's current composition.")
            entry.position = position
        entry.status = target_state
        entry.save(update_fields=["status", "position", "updated_at"])
        return entry

    return write_team(user, change)
