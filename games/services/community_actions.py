from django.core.exceptions import PermissionDenied
from django.db.models import F
from django.http import Http404
from django.utils import timezone

from games.community_forms import CommentForm, EventForm, PostForm, validate_demo_text
from games.community_models import (
    Community, CommunityComment, CommunityEvent, CommunityGameInterest, CommunityMembership, CommunityPost,
    CommunityPostLike, CommunityReport, Moderation,
)
from .community_catalog import (
    active_communities, build_snapshot, canonical_games, eligible_games, library_entries_for_games, snapshot_ids,
)
from .database import serialized_write
from .library_entries import add_catalog_game
from .community_recommendations import ranked_community_games


class InvalidInput(Exception):
    pass


class StaleSubmission(Exception):
    pass


class FormErrors(InvalidInput):
    def __init__(self, form):
        self.errors = {field: list(errors) for field, errors in form.errors.items()}
        super().__init__("Check the highlighted form fields and try again.")


def write_community(operation):
    def lock():
        Community.objects.filter(pk__isnull=True).update(is_active=F("is_active"))

    return serialized_write(operation, lock)


def community_by_slug(slug):
    community = active_communities().filter(slug=slug).first()
    if community is None:
        raise Http404
    return community


def membership_for(community, user_id, *, required=False):
    membership = CommunityMembership.objects.filter(community=community, user_id=user_id).first()
    if membership is None and required:
        raise PermissionDenied
    return membership


def visible_content(query):
    return query.filter(moderation_status=Moderation.APPROVED, removed_at__isnull=True)


def post_in(community, pk, *, public=True):
    query = CommunityPost.objects.filter(community=community, pk=pk, removed_at__isnull=True).select_related("game")
    post = (visible_content(query) if public else query).first()
    if post is None:
        raise Http404
    return post


def event_in(community, pk):
    event = visible_content(CommunityEvent.objects.filter(community=community, pk=pk)).select_related("community", "game").first()
    if event is None:
        raise Http404
    return event


def change_membership(community, user, action):
    if action == "join":
        CommunityMembership.objects.get_or_create(community=community, user=user)
        return "You joined this community."

    CommunityMembership.objects.filter(community=community, user=user).delete()
    CommunityPostLike.objects.filter(post__community=community, user=user).delete()
    return "You left this community."


def canonical_selection(game_id):
    selected = canonical_games(eligible_games().filter(pk=game_id)).get(game_id)
    if selected is None:
        raise Http404
    return selected[0]


def change_interest(community, user, game_id, action):
    membership = membership_for(community, user.pk, required=True)
    interests = CommunityGameInterest.objects.filter(membership=membership)
    if action == "remove":
        interests.filter(game_id=game_id).delete()
        return "Interest removed."

    game = canonical_selection(game_id)
    existing = canonical_games(eligible_games().filter(pk__in=interests.values("game_id")))
    if game.pk not in {item.pk for item, _ in existing.values()}:
        CommunityGameInterest.objects.get_or_create(membership=membership, game=game)
    return "Interest saved."


def publish_statistics(community):
    if not community.is_active:
        raise InvalidInput("Activate the community before publishing statistics.")
    if community.statistics_published_at:
        raise StaleSubmission("This community already has a published snapshot.")
    snapshot = build_snapshot(community)
    if snapshot is None:
        raise InvalidInput("Not enough community data yet.")
    community.statistics_snapshot = snapshot
    community.statistics_published_at = timezone.now()
    community.save(update_fields=["statistics_snapshot", "statistics_published_at"])


def plan_to_play(community, user, game_id, *, recommended=False):
    allowed = snapshot_ids(community, "game_ids")
    if recommended:
        allowed = {game.pk for game, _, _ in ranked_community_games(community) or ()}
    if game_id not in allowed:
        raise Http404
    selected = canonical_selection(game_id)
    existing = library_entries_for_games(user.pk, [selected]).get(selected.pk)
    if existing is None:
        entry, created = add_catalog_game(user, selected.pk)
        if entry is None:
            raise Http404
        if created:
            return "Saved as Plan to Play in My Library."
    return "This game is already in My Library."


def validate_form(form):
    if not form.is_valid():
        raise FormErrors(form)
    return form.cleaned_data


def scoped_game(community, game_id):
    selected = canonical_selection(game_id) if game_id else None
    if community.game_id:
        if selected and selected.pk != community.game_id:
            raise InvalidInput("Use the game linked to this community.")
        return community.game
    return selected


def save_post(community, user, data, post=None, *, publish=False):
    membership_for(community, user.pk, required=True)
    form = PostForm(data, instance=post or CommunityPost(community=community, author=user))
    game_id = validate_form(form).get("game_id")
    if post is None:
        try:
            form.instance.game = scoped_game(community, game_id)
        except Http404:
            form.add_error("game_id", "Choose an available game from the local catalog.")
            raise FormErrors(form) from None
    return save_moderated_form(form, publish=publish)


def save_comment(community, post, user, data, comment=None, *, publish=False):
    membership_for(community, user.pk, required=True)
    form = CommentForm(data, instance=comment or CommunityComment(post=post, author=user))
    return save_moderated_form(form, publish=publish)


def submit_event(community, user, data):
    if not user.has_perm("games.add_communityevent"):
        raise PermissionDenied
    event = CommunityEvent(community=community, organizer=user)
    form = EventForm(data, instance=event)
    cleaned = validate_form(form)
    if cleaned["scheduled_at"] <= timezone.now():
        raise InvalidInput("Choose a future date for the demo event.")
    event.game = scoped_game(community, cleaned["game_id"])
    event.save()


def save_moderated_form(form, *, publish=False):
    validate_form(form)
    if form.instance.pk and not form.has_changed():
        return "No changes to save."
    record = form.save(commit=False)
    if publish and record.pk and record.moderation_status == Moderation.REJECTED:
        raise PermissionDenied
    record.moderation_status = Moderation.APPROVED if publish else Moderation.PENDING
    record.save()
    return "Published." if publish else "Saved for moderation."


def own_content(model, user, **scope):
    record = model.objects.filter(**scope, author=user).first()
    if record is None:
        raise Http404
    return record


def remove_content(record):
    if record.removed_at is None:
        record.removed_at = timezone.now()
        record.save(update_fields=["removed_at", "updated_at"])


def change_like(community, post, user, action):
    membership_for(community, user.pk, required=True)
    likes = CommunityPostLike.objects.filter(post=post, user=user)
    if action == "like":
        CommunityPostLike.objects.get_or_create(post=post, user=user)
        return "Like saved."
    likes.delete()
    return "Like removed."


def submit_report(target, user, category):
    target_fields = {CommunityPost: "post", CommunityComment: "comment", CommunityEvent: "event"}
    if user.pk == (target.organizer_id if isinstance(target, CommunityEvent) else target.author_id):
        raise InvalidInput("Choose content submitted by another participant.")
    if category not in CommunityReport.Category.values:
        raise InvalidInput("Choose a report reason.")
    CommunityReport.objects.get_or_create(
        reporter=user, **{target_fields[type(target)]: target}, defaults={"category": category},
    )
    return "Your report was received."


def moderate_content(record, moderator, status, revision, *, event_state=None):
    if record.removed_at or revision != record.updated_at:
        raise StaleSubmission("The content changed. Reload the current version before moderating.")
    if not (record.post.community.is_active if isinstance(record, CommunityComment) else record.community.is_active):
        raise InvalidInput("The community is inactive.")
    creator = record.organizer_id if isinstance(record, CommunityEvent) else record.author_id
    if creator == moderator.pk:
        raise PermissionDenied
    if status == Moderation.APPROVED:
        for field in ("title", "content", "description"):
            if value := getattr(record, field, None):
                validate_demo_text(value)
        if isinstance(record, CommunityComment) and (
            record.post.removed_at or record.post.moderation_status != Moderation.APPROVED
        ):
            raise InvalidInput("Approve the parent post before approving this comment.")
    record.moderation_status = status
    fields = ["moderation_status", "updated_at"]
    if event_state is not None:
        record.event_status = event_state
        fields.append("event_status")
    record.save(update_fields=fields)
