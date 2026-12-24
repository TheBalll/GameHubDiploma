from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.core.validators import MaxLengthValidator, RegexValidator

from .services.community_references import clear_pulse_records, clear_leadership_notice, detach_discussion_game, protect_community_game, protect_community_reference


class Moderation(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"


def allowed(field, choices, name):
    return models.CheckConstraint(condition=models.Q(**{f"{field}__in": choices.values}), name=name)


class Community(models.Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=120, unique=True)
    description = models.TextField(validators=[MaxLengthValidator(2000)])
    game = models.OneToOneField(
        "games.Game", null=True, blank=True, on_delete=protect_community_game, related_name="+",
    )
    welcome = models.TextField(blank=True, editable=False)
    city_theme = models.CharField(max_length=80, blank=True)
    country_code = models.CharField(max_length=2, blank=True, validators=[RegexValidator(r"^[A-Z]{2}$")])
    cover_asset = models.CharField(
        max_length=120, blank=True,
        validators=[RegexValidator(r"\A/games-demo-assets/[a-z0-9-]+\.png\Z")],
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    statistics_snapshot = models.JSONField(null=True, editable=False)
    statistics_published_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        permissions = [("publish_community_statistics", "Can publish community statistics")]
        indexes = [models.Index(fields=["is_active", "city_theme", "name"], name="community_city_idx")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(slug=Lower("slug")) & ~models.Q(slug="") & ~models.Q(name="")
                    & (
                        (models.Q(game__isnull=True) & ~models.Q(city_theme=""))
                        | models.Q(game__isnull=False, city_theme="", country_code="")
                    )
                ),
                name="community_valid_identity",
            ),
            models.CheckConstraint(
                condition=models.Q(statistics_snapshot__isnull=True, statistics_published_at__isnull=True)
                | models.Q(statistics_snapshot__isnull=False, statistics_published_at__isnull=False),
                name="community_snapshot_pair",
            ),
        ]

    def __str__(self):
        return self.name


class LeadershipNotice(models.Model):
    community = models.ForeignKey(Community, on_delete=clear_leadership_notice)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=clear_leadership_notice)
    retry_at = models.DateTimeField()
    unread = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["community", "user"], name="leadership_notice_once")]


class CommunityMembership(models.Model):
    class Role(models.TextChoices):
        MEMBER = "member", "Member"
        INTERIM = "interim_leader", "Interim Leader"
        LEADER = "leader", "Community Leader"

    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER, editable=False)
    role_assigned_at = models.DateTimeField(null=True, editable=False)
    last_leader_activity_at = models.DateTimeField(null=True, editable=False)
    active_days = models.JSONField(default=list, editable=False)

    community = models.ForeignKey(Community, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=protect_community_reference, related_name="+")
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["community", "user"], name="community_member_once"),
            models.UniqueConstraint(fields=["community"], condition=models.Q(role__in=["interim_leader", "leader"]),
                                    name="one_community_leader"),
            models.CheckConstraint(name="valid_community_role", condition=(
                models.Q(role="member", role_assigned_at=None, last_leader_activity_at=None)
                | models.Q(role__in=["interim_leader", "leader"], role_assigned_at__isnull=False,
                           last_leader_activity_at__isnull=False)
            )),
        ]


class CommunityGameInterest(models.Model):
    membership = models.ForeignKey(CommunityMembership, on_delete=models.CASCADE)
    game = models.ForeignKey("games.Game", on_delete=protect_community_reference, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["membership", "game"], name="community_interest_once"),
        ]


class ModeratedContent(models.Model):
    moderation_status = models.CharField(max_length=8, choices=Moderation.choices, default=Moderation.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    removed_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        abstract = True


class CommunityPost(ModeratedContent):
    pinned = models.BooleanField(default=False, editable=False)
    class Category(models.TextChoices):
        GENERAL = "general", "General Gaming"
        RECOMMENDATIONS = "recommendations", "Game Recommendations"
        DISCUSSIONS = "discussions", "Game Discussions"
        NEWS = "news", "Gaming News"
        UPCOMING = "upcoming", "Upcoming Games"
        ESPORTS = "esports", "Esports"
        TIPS = "tips", "Strategy & Tips"

    community = models.ForeignKey(Community, on_delete=models.PROTECT)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=protect_community_reference, related_name="+")
    game = models.ForeignKey(
        "games.Game", null=True, blank=True, on_delete=detach_discussion_game, related_name="+", db_index=False,
    )
    title = models.CharField(max_length=160)
    content = models.TextField(validators=[MaxLengthValidator(4000)])
    category = models.CharField(max_length=24, choices=Category.choices)

    class Meta:
        indexes = [
            models.Index(fields=["community", "moderation_status", "-created_at", "-id"], name="community_posts_idx"),
            models.Index(fields=["game", "moderation_status", "-created_at", "-id"], name="community_related_post_idx"),
        ]
        constraints = [
            allowed("moderation_status", Moderation, "community_post_valid_mod"),
            models.CheckConstraint(condition=~models.Q(title="") & ~models.Q(content=""), name="community_post_has_text"),
        ]


CommunityPost._meta.constraints.append(allowed("category", CommunityPost.Category, "community_post_valid_cat"))


class CommunityComment(ModeratedContent):
    post = models.ForeignKey(CommunityPost, on_delete=models.PROTECT)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=protect_community_reference, related_name="+")
    content = models.TextField(validators=[MaxLengthValidator(2000)])

    class Meta:
        indexes = [models.Index(fields=["post", "moderation_status", "created_at", "id"], name="community_comments_idx")]
        constraints = [
            allowed("moderation_status", Moderation, "community_comment_valid_mod"),
            models.CheckConstraint(condition=~models.Q(content=""), name="community_comment_has_text"),
        ]


class CommunityPostLike(models.Model):
    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=protect_community_reference, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["post", "user"], name="community_like_once"),
        ]


class CommunityEvent(ModeratedContent):
    class City(models.TextChoices):
        BURGAS = "burgas", "Burgas"
        PLEVEN = "pleven", "Pleven"
        PLOVDIV = "plovdiv", "Plovdiv"
        RUSE = "ruse", "Ruse"
        SOFIA = "sofia", "Sofia"
        STARA_ZAGORA = "stara_zagora", "Stara Zagora"
        VARNA = "varna", "Varna"
        TARNOVO = "veliko_tarnovo", "Veliko Tarnovo"

    class Venue(models.TextChoices):
        LIBRARY = "library", "Public library"
        CENTRE = "centre", "Community centre"
        EXPO = "expo", "Gaming expo"

    city = models.CharField(max_length=20, choices=City.choices, blank=True, default="")
    venue_type = models.CharField(max_length=12, choices=Venue.choices, blank=True, default="")

    challenge_goal = models.CharField(max_length=200, blank=True, editable=False)
    class Category(models.TextChoices):
        VIDEO = "video", "Video Gaming"
        COMPETITIVE = "competitive", "Competitive Gaming"
        ESPORTS = "esports", "Esports Tournaments"
        GAMING_NIGHT = "gaming_night", "Gaming Nights"
        CASUAL = "casual", "Casual Gaming"
        STRATEGY = "strategy", "Strategy Games"
        RACING = "racing", "Racing Games"
        BOARD = "board", "Board Games"
        TABLETOP = "tabletop", "Tabletop RPG"

    class Age(models.TextChoices):
        ALL_AGES = "all_ages", "All Ages"
        TEEN = "teen_13_plus", "13+"

    class Supervision(models.TextChoices):
        ONLINE = "moderated_online", "Moderated Online Demo"
        FACILITATED = "facilitated_demo", "Facilitated Demo"

    class State(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    community = models.ForeignKey(Community, on_delete=models.PROTECT)
    organizer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=protect_community_reference, related_name="+")
    game = models.ForeignKey("games.Game", null=True, blank=True, on_delete=protect_community_reference, related_name="+")
    title = models.CharField(max_length=160)
    description = models.TextField(validators=[MaxLengthValidator(4000)])
    category = models.CharField(max_length=24, choices=Category.choices)
    scheduled_at = models.DateTimeField()
    age_category = models.CharField(max_length=16, choices=Age.choices)
    supervision = models.CharField(max_length=24, choices=Supervision.choices)
    event_status = models.CharField(max_length=10, choices=State.choices, default=State.SCHEDULED)

    class Meta:
        indexes = [
            models.Index(fields=["community", "moderation_status", "scheduled_at", "id"], name="community_events_idx"),
            models.Index(fields=["moderation_status", "scheduled_at", "id"], name="community_event_date_idx"),
        ]
        constraints = [
            allowed("moderation_status", Moderation, "community_event_valid_mod"),
            models.CheckConstraint(condition=~models.Q(title="") & ~models.Q(description=""), name="community_event_has_text"),
        ]


CommunityEvent._meta.constraints.extend([
    models.CheckConstraint(
        condition=models.Q(city="", venue_type="") | models.Q(
            city__in=CommunityEvent.City.values, venue_type__in=CommunityEvent.Venue.values,
            supervision=CommunityEvent.Supervision.FACILITATED, challenge_goal="",
        ),
        name="community_example_location",
    ),
    allowed("category", CommunityEvent.Category, "community_event_valid_cat"),
    allowed("age_category", CommunityEvent.Age, "community_event_valid_age"),
    allowed("supervision", CommunityEvent.Supervision, "community_event_valid_super"),
    allowed("event_status", CommunityEvent.State, "community_event_valid_state"),
])


class CommunityReport(models.Model):
    class Category(models.TextChoices):
        HARASSMENT = "harassment", "Harassment"
        PERSONAL = "personal_information", "Personal Information"
        COORDINATION = "unsafe_coordination", "Unsafe Coordination"
        SPAM = "spam", "Spam"
        OTHER = "other", "Other"

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        UPHELD = "upheld", "Upheld"
        DISMISSED = "dismissed", "Dismissed"

    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=protect_community_reference, related_name="+")
    post = models.ForeignKey(CommunityPost, on_delete=models.PROTECT, null=True, blank=True)
    comment = models.ForeignKey(CommunityComment, on_delete=models.PROTECT, null=True, blank=True)
    event = models.ForeignKey(CommunityEvent, on_delete=models.PROTECT, null=True, blank=True)
    category = models.CharField(max_length=24, choices=Category.choices)
    status = models.CharField(max_length=9, choices=State.choices, default=State.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["status", "created_at", "id"], name="community_report_queue_idx")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(post__isnull=False, comment__isnull=True, event__isnull=True)
                | models.Q(post__isnull=True, comment__isnull=False, event__isnull=True)
                | models.Q(post__isnull=True, comment__isnull=True, event__isnull=False),
                name="community_report_one_target",
            ),
            *[
                models.UniqueConstraint(
                    fields=["reporter", target], condition=models.Q(**{f"{target}__isnull": False}),
                    name=f"community_report_{target}_once",
                )
                for target in ("post", "comment", "event")
            ],
        ]


CommunityReport._meta.constraints.extend([
    allowed("category", CommunityReport.Category, "community_report_valid_cat"),
    allowed("status", CommunityReport.State, "community_report_valid_state"),
])


class ActivityParticipation(models.Model):
    """One membership's choice for a supervised example activity."""
    membership = models.ForeignKey(CommunityMembership, on_delete=models.CASCADE)
    event = models.ForeignKey(CommunityEvent, on_delete=models.CASCADE)
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["membership", "event"], name="one_activity_choice"),
        ]


class ActivityPreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=clear_pulse_records, related_name="+")
    city = models.CharField(max_length=20, choices=CommunityEvent.City.choices, blank=True)
    online = models.BooleanField(default=True)
    in_person = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(online=True) | models.Q(in_person=True),
                                   name="activity_format_required"),
            models.CheckConstraint(condition=models.Q(city__in=["", *CommunityEvent.City.values]),
                                   name="preferred_activity_city"),
        ]


class PulseIdea(models.TextChoices):
    WORKSHOP = "workshop", "Creative workshop"
    CHALLENGE = "challenge", "Strategy challenge"
    DISCUSSION = "discussion", "Game design discussion"


class PulseVote(models.Model):
    membership = models.OneToOneField(CommunityMembership, on_delete=clear_pulse_records, related_name="+")
    idea = models.CharField(max_length=12, choices=PulseIdea.choices)

    class Meta:
        constraints = [allowed("idea", PulseIdea, "pulse_valid_vote")]


class PulseDecision(models.Model):
    community = models.ForeignKey(Community, on_delete=clear_pulse_records, related_name="+")
    round_number = models.PositiveIntegerField()
    idea = models.CharField(max_length=12, choices=PulseIdea.choices)
    votes = models.PositiveIntegerField()
    activity = models.OneToOneField(CommunityEvent, on_delete=models.PROTECT, related_name="pulse_decision")

    class Meta:
        constraints = [
            allowed("idea", PulseIdea, "pulse_valid_decision"),
            models.UniqueConstraint(fields=["community", "round_number"], name="one_pulse_decision_per_round"),
        ]


class ActivityRecap(models.Model):
    activity = models.OneToOneField(CommunityEvent, on_delete=clear_pulse_records, related_name="recap")
    discussion = models.OneToOneField(CommunityPost, on_delete=clear_pulse_records, related_name="+")
