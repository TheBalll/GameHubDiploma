"""Discussion reads and transactional actions scoped to one game community."""
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Exists, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404

from games.community_models import ActivityRecap, CommunityPost, CommunityComment, CommunityPostLike, CommunityReport, Moderation
from .leadership import current_role, Role
from .community_actions import (
    StaleSubmission, change_like, membership_for, moderate_content, remove_content,
    save_comment, save_post, submit_report,
)


def key(data, field):
    value = data.get(field, "")
    if not (value.isascii() and value.isdecimal() and len(value) <= 19 and 0 < int(value) < 2**63):
        raise Http404
    return int(value)


def may_review(user, model):
    return user.is_staff and user.has_perm("games.change_" + model._meta.model_name)


def visible(user, model, full=False):
    allowed = Q(moderation_status=Moderation.APPROVED) | Q(author=user)
    if full or may_review(user, model):
        allowed |= Q(moderation_status=Moderation.PENDING)
    return model.objects.filter(allowed, removed_at=None)


def annotated(query, user, field, full):
    reports = CommunityReport.objects.filter(**{field: OuterRef("pk")})
    query = query.select_related("author__profile").defer(
        "author__password", "author__email", "author__profile__bio",
    ).annotate(reported=Exists(reports.filter(reporter=user)))
    if full or (may_review(user, query.model) and may_review(user, CommunityReport)):
        query = query.annotate(flags=Count(
            "communityreport", filter=Q(communityreport__status="pending"), distinct=True,
        ))
    return query


def discussions(row, game, user, params, paginate):
    full = current_role(row, user) == Role.LEADER
    sort = params.get("sort", "latest")
    orders = {"latest": (), "popular": ("-likes",), "discussed": ("-replies",)}
    if sort not in orders:
        sort = "latest"
    posts = annotated(visible(user, CommunityPost, full).filter(community=row, game=game), user, "post", full).annotate(
        is_recap=Exists(ActivityRecap.objects.filter(discussion_id=OuterRef("pk"))),
        waiting=Exists(visible(user, CommunityComment, full).filter(
            post_id=OuterRef("pk"), moderation_status=Moderation.PENDING,
        )),
        likes=Count("communitypostlike", distinct=True),
        liked=Exists(CommunityPostLike.objects.filter(post_id=OuterRef("pk"), user=user)),
        replies=Count("communitycomment", distinct=True, filter=Q(
            communitycomment__removed_at=None, communitycomment__moderation_status=Moderation.APPROVED,
        )),
    ).order_by("-pinned", *orders[sort], "-created_at", "-pk")
    context = dict(sort=sort, review=full or may_review(user, CommunityPost),
                   review_comments=full or may_review(user, CommunityComment),
                   report_reasons=CommunityReport.Category.choices, categories=CommunityPost.Category.choices)
    if "topic" in params:
        topic = get_object_or_404(posts, pk=key(params, "topic"), moderation_status=Moderation.APPROVED)
        comments = annotated(visible(user, CommunityComment, full).filter(post=topic), user, "comment", full)
        context.update(topic=topic, entries=paginate(comments.order_by("-created_at", "-pk")))
    else:
        context["entries"] = paginate(posts)
    return context


def act(row, game, user, data):
    action = data.get("action")
    if action not in ("like", "unlike", "comment", "edit", "remove", "report",
                      "approve", "reject", "uphold", "dismiss", "pin", "unpin", "hide_spam"):
        raise PermissionDenied
    post = get_object_or_404(CommunityPost, pk=key(data, "post_id"), community=row, game=game, removed_at=None)
    target = post
    if "comment_id" in data:
        if post.moderation_status != Moderation.APPROVED:
            raise Http404
        target = get_object_or_404(CommunityComment, pk=key(data, "comment_id"), post=post, removed_at=None)
    role = current_role(row, user)
    if action in ("pin", "unpin", "hide_spam"):
        if role == Role.MEMBER or target.moderation_status != Moderation.APPROVED:
            raise PermissionDenied
        if data.get("revision") != target.updated_at.isoformat():
            raise StaleSubmission("Content changed. Refresh and retry.")
        if action == "hide_spam":
            if target.author_id == user.pk:
                raise PermissionDenied
            moderate_content(target, user, Moderation.REJECTED, target.updated_at)
            return "Spam hidden."
        if target is not post or post.pinned == (action == "pin"):
            raise PermissionDenied
        post.pinned = action == "pin"
        post.save(update_fields=["pinned", "updated_at"])
        return "Pinned." if post.pinned else "Unpinned."
    if action in ("approve", "reject", "uphold", "dismiss"):
        if (role != Role.LEADER and not may_review(user, type(target))) or target.author_id == user.pk:
            raise PermissionDenied
        reported = action in ("uphold", "dismiss")
        if target.moderation_status != (Moderation.APPROVED if reported else Moderation.PENDING):
            raise Http404
        if data.get("revision") != target.updated_at.isoformat():
            raise StaleSubmission("Content changed. Refresh and retry.")
        if reported:
            if role != Role.LEADER and not may_review(user, CommunityReport):
                raise PermissionDenied
            flags = CommunityReport.objects.filter(status="pending", **{
                "post" if target is post else "comment": target,
            })
            if not flags.exists():
                raise Http404
            flags.update(status="upheld" if action == "uphold" else "dismissed")
            if action == "dismiss":
                return "Reports dismissed."
        status = Moderation.APPROVED if action == "approve" else Moderation.REJECTED
        moderate_content(target, user, status, target.updated_at)
        return "Review saved."
    membership_for(row, user.pk, required=True)
    if action in ("edit", "remove"):
        if target.author_id != user.pk:
            raise PermissionDenied
        if data.get("revision") != target.updated_at.isoformat():
            raise StaleSubmission("Content changed. Refresh and retry.")
        if action == "remove":
            remove_content(target)
            return "Removed."
        if target is post:
            if ActivityRecap.objects.filter(discussion=post).exists() and len(data.get("content", "").strip()) > 600:
                raise StaleSubmission("Keep the recap to 600 characters or fewer.")
            return save_post(row, user, data, post, publish=True)
        return save_comment(row, post, user, data, target, publish=True)
    if target.moderation_status != Moderation.APPROVED:
        raise Http404
    if action == "report":
        return submit_report(target, user, data.get("category"))
    if target is not post:
        raise Http404
    if action == "comment":
        return save_comment(row, post, user, data, publish=True)
    return change_like(row, post, user, action)
