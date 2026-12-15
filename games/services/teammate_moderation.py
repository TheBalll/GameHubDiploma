"""Revision-bound decisions for synthetic listings and reports."""

from collections import Counter

from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404

from games.community_forms import validate_demo_text
from games.community_models import CommunityReport, Moderation
from games.teammate_models import ListingState, TeamListing, TeamReport

from .community_actions import InvalidInput, StaleSubmission
from .community_catalog import eligible_games
from .teammate_access import active_demo_ids, moderated_listings
from .teammate_actions import active_positions, cancel_pending, check_revision, validate_positions, write_team
from .teammate_discovery import visible_listings


def report_listing(user, team_id, category, revision):
    def submit(demo):
        team = get_object_or_404(visible_listings(demo).exclude(owner=user), pk=team_id)
        check_revision(team, revision)
        if category not in CommunityReport.Category.values:
            raise InvalidInput("Choose a reason for reporting this listing.")
        _, created = TeamReport.objects.get_or_create(
            team=team, reporter=user, listing_revision=team.updated_at, defaults={"category": category},
        )
        return created

    return write_team(user, submit)


def review_queue(model, user, demo):
    accounts = active_demo_ids(demo)
    if model is TeamReport:
        return TeamReport.objects.filter(team__owner_id__in=accounts, reporter_id__in=accounts).exclude(
            team__owner=user,
        ).exclude(reporter=user).select_related("team__game", "team__community")
    return moderated_listings(TeamListing.objects.filter(owner_id__in=accounts)).exclude(owner=user).select_related("game", "community")


def can_review(user, model, *, change):
    if not user.is_active or not user.is_staff:
        return False
    name = model._meta.model_name
    if not user.has_perm(f"games.change_{name}") and (change or not user.has_perm(f"games.view_{name}")):
        return False
    if model is TeamReport:
        return can_review(user, TeamListing, change=False)
    return True


def _record_decision(user, obj, decision):
    # Keep listing text and the reporter's identity out of the admin activity log.
    LogEntry.objects.create(
        user=user, content_type=ContentType.objects.get_for_model(obj), object_id=str(obj.pk),
        object_repr=f"Demo {obj._meta.verbose_name} #{obj.pk}", action_flag=CHANGE,
        change_message=f"Decision recorded: {decision}.",
    )


def _apply_listing_decision(user, team, decision):
    if team.lifecycle == ListingState.ARCHIVED:
        raise InvalidInput("Archived listings cannot be changed.")
    if decision not in (Moderation.APPROVED, Moderation.REJECTED) or team.moderation_status == decision:
        raise InvalidInput("Choose a new moderation decision.")
    if decision == Moderation.APPROVED:
        if team.moderation_status != Moderation.PENDING:
            raise InvalidInput("The organizer must submit a revised listing for review.")
        if team.community_id and not team.community.is_active:
            raise InvalidInput("The community is inactive. Ask the organizer to update the listing.")
        if not eligible_games().filter(pk=team.game_id).exists():
            raise InvalidInput("The selected game is no longer available.")
        for text in (team.title, team.description):
            validate_demo_text(text)
        team.full_clean(validate_unique=False, validate_constraints=False)
        validate_positions(Counter(active_positions(team).values_list("role", flat=True)))
    else:
        cancel_pending(team)
    team.moderation_status = decision
    team.save(update_fields=["moderation_status", "updated_at"])
    _record_decision(user, team, decision)


def review_item(user, model, object_id, decision, revision):
    """Reload permissions and the reviewed version under the same lock as the write."""
    def review(demo):
        moderator = get_user_model().objects.get(pk=user.pk)
        if model not in (TeamListing, TeamReport) or not can_review(moderator, model, change=True):
            raise PermissionDenied
        item = get_object_or_404(review_queue(model, moderator, demo), pk=object_id)
        team = item if model is TeamListing else item.team
        check_revision(team, revision)
        if model is TeamListing:
            _apply_listing_decision(moderator, team, decision)
            return team

        if item.status != CommunityReport.State.PENDING:
            raise StaleSubmission("Another decision has already been recorded. Refresh the reports list.")
        if decision == CommunityReport.State.UPHELD:
            if not can_review(moderator, TeamListing, change=True):
                raise PermissionDenied
            if item.listing_revision != team.updated_at or team.moderation_status != Moderation.APPROVED:
                raise StaleSubmission("The report refers to an earlier version. Review the current listing separately.")
            _apply_listing_decision(moderator, team, Moderation.REJECTED)
        elif decision != CommunityReport.State.DISMISSED:
            raise InvalidInput("Choose whether to uphold or dismiss this report.")
        item.status = decision
        item.save(update_fields=["status"])
        _record_decision(moderator, item, decision)
        return item

    return write_team(user, review)
