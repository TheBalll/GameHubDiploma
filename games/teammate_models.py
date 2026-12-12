from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import Q

from .community_models import CommunityReport, Moderation, allowed
from .services.teammate_references import protect_teammate_reference
from .teammate_options import MAX_TEAM_SIZE, ROLE_CHOICES, ROLES, GameMode, Playstyle, TeamObjective


class ListingState(models.TextChoices):
    OPEN = "open", "Open"
    CLOSED = "closed", "Closed"
    ARCHIVED = "archived", "Archived"


class ParticipationState(models.TextChoices):
    PENDING = "pending", "Pending"
    ACCEPTED = "accepted", "Accepted"
    REJECTED = "rejected", "Rejected"
    CANCELLED = "cancelled", "Cancelled"
    LEFT = "left", "Left"
    ENDED = "ended", "Ended"


ACTIVE_PARTICIPATION = (ParticipationState.PENDING, ParticipationState.ACCEPTED)
POSITION_ASSIGNED = (ParticipationState.ACCEPTED, ParticipationState.LEFT, ParticipationState.ENDED)


class TeamListing(models.Model):
    game = models.ForeignKey("games.Game", on_delete=protect_teammate_reference, related_name="teammate_listings",
                             db_index=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=protect_teammate_reference,
                              related_name="owned_team_listings", db_index=False)
    community = models.ForeignKey("games.Community", on_delete=protect_teammate_reference, null=True, blank=True,
                                  related_name="team_listings", db_index=False)
    title = models.CharField(max_length=100)
    description = models.TextField(max_length=1500)
    objective = models.CharField(max_length=24, choices=TeamObjective.choices)
    mode = models.CharField(max_length=16, choices=GameMode.choices)
    playstyle = models.CharField(max_length=16, choices=Playstyle.choices)
    owner_role = models.CharField(max_length=24, choices=ROLE_CHOICES)
    lifecycle = models.CharField(max_length=8, choices=ListingState.choices, default=ListingState.OPEN)
    moderation_status = models.CharField(max_length=8, choices=Moderation.choices, default=Moderation.PENDING)
    submission_id = models.UUIDField(unique=True, default=uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            allowed("lifecycle", ListingState, "team_listing_valid_state"),
            allowed("moderation_status", Moderation, "team_listing_valid_mod"),
            allowed("objective", TeamObjective, "team_listing_valid_goal"),
            allowed("mode", GameMode, "team_listing_valid_mode"),
            allowed("playstyle", Playstyle, "team_listing_valid_style"),
            models.CheckConstraint(condition=Q(owner_role__in=tuple(ROLES)), name="team_listing_valid_role"),
            models.CheckConstraint(condition=~Q(title="") & ~Q(description=""), name="team_listing_has_text"),
        ]
        indexes = [
            models.Index(fields=["owner", "lifecycle", "-updated_at", "-id"], name="team_listing_owner_idx"),
            models.Index(fields=["lifecycle", "moderation_status", "-created_at", "-id"], name="team_listing_browse_idx"),
            models.Index(fields=["game", "lifecycle", "moderation_status", "-created_at", "-id"], name="team_listing_game_idx"),
            models.Index(fields=["community", "lifecycle", "moderation_status", "-created_at", "-id"], name="team_listing_comm_idx"),
        ]

    def __str__(self):
        return self.title


class TeamPosition(models.Model):
    team = models.ForeignKey(TeamListing, on_delete=models.PROTECT, related_name="positions", db_index=False)
    number = models.PositiveSmallIntegerField()
    role = models.CharField(max_length=24, choices=ROLE_CHOICES)
    retired_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(number__range=(1, MAX_TEAM_SIZE - 1)), name="team_position_valid_number"),
            models.CheckConstraint(condition=Q(role__in=tuple(ROLES)), name="team_position_valid_role"),
            models.UniqueConstraint(fields=["team", "number"], condition=Q(retired_at__isnull=True),
                                    name="team_position_active_number"),
        ]
        indexes = [models.Index(fields=["team", "retired_at", "role"], name="team_position_roles_idx")]


class TeamParticipation(models.Model):
    team = models.ForeignKey(TeamListing, on_delete=models.PROTECT, related_name="participations", db_index=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=protect_teammate_reference,
                             related_name="team_participations", db_index=False)
    position = models.ForeignKey(TeamPosition, on_delete=models.PROTECT, null=True, blank=True,
                                 related_name="participations")
    requested_role = models.CharField(max_length=24, choices=ROLE_CHOICES)
    status = models.CharField(max_length=9, choices=ParticipationState.choices, default=ParticipationState.PENDING)
    submission_id = models.UUIDField(unique=True, default=uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            allowed("status", ParticipationState, "team_participation_state"),
            models.CheckConstraint(condition=Q(requested_role__in=tuple(ROLES)), name="team_participation_role"),
            models.CheckConstraint(
                condition=(Q(status__in=POSITION_ASSIGNED, position__isnull=False)
                           | (~Q(status__in=POSITION_ASSIGNED) & Q(position__isnull=True))),
                name="team_participation_position",
            ),
            models.UniqueConstraint(fields=["team", "user"], condition=Q(status__in=ACTIVE_PARTICIPATION),
                                    name="team_participation_active"),
            models.UniqueConstraint(fields=["position"], condition=Q(status=ParticipationState.ACCEPTED),
                                    name="team_participation_one_seat"),
        ]
        indexes = [
            models.Index(fields=["user", "status", "-updated_at", "-id"], name="team_part_user_idx"),
            models.Index(fields=["team", "status", "-created_at", "-id"], name="team_part_team_idx"),
        ]


class TeamReport(models.Model):
    team = models.ForeignKey(TeamListing, on_delete=models.PROTECT, related_name="reports", db_index=False)
    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=protect_teammate_reference,
                                 related_name="team_reports")
    category = models.CharField(max_length=24, choices=CommunityReport.Category.choices)
    status = models.CharField(max_length=9, choices=CommunityReport.State.choices, default=CommunityReport.State.PENDING)
    listing_revision = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            allowed("category", CommunityReport.Category, "team_report_valid_category"),
            allowed("status", CommunityReport.State, "team_report_valid_state"),
            models.UniqueConstraint(fields=["team", "reporter", "listing_revision"], name="team_report_once_per_version"),
        ]
        indexes = [models.Index(fields=["status", "created_at", "id"], name="team_report_queue_idx")]
