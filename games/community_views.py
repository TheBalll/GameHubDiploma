from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import OperationalError
from django.db.models import Exists, OuterRef, Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers, patch_vary_headers

from config.error_views import forbidden, not_found

from .community_forms import CommentForm, EventForm, PostForm, ReportForm
from .community_models import CommunityComment, CommunityEvent, CommunityMembership, CommunityPost, CommunityPostLike
from .http_errors import database_busy_response
from .models import Game
from .services.community_access import ASSET_PATH, asset_path, demo_alias, demo_viewer
from .services.community_actions import (
    FormErrors, InvalidInput, StaleSubmission, change_interest, change_like, change_membership, community_by_slug,
    event_in, membership_for, own_content, plan_to_play, post_in, remove_content, save_comment, save_post,
    submit_event, submit_report, visible_content, write_community,
)
from .services.community_catalog import (
    active_communities, canonical_games, catalog_communities, catalog_filters, catalog_picker,
    eligible_games, related_game_ids, snapshot_context,
)
from .services.community_recommendations import recommendations_context


PAGE_SIZE = 12
STARTERS = {
    "general": "What would you tell someone starting {game} for the first time?",
    "recommendations": "Who would enjoy {game}, and what would you recommend playing next?",
    "discussions": "Which design decision in {game} makes the biggest difference to how it feels to play?",
    "news": "What change would you follow most closely in future updates about {game}?",
    "upcoming": "What would you look for in a future release similar to {game}?",
    "esports": "Which skill is most interesting to watch when people compete in a game like {game}?",
    "tips": "What simple strategy helped you improve at {game}?",
}


def wants_json(request):
    return request.get_preferred_type(("text/html", "application/json")) == "application/json"


def protected(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            if not demo_viewer(request):
                raise Http404
            response = view(request, *args, **kwargs)
        except Http404 as error:
            response = not_found(request, error)
        except PermissionDenied as error:
            response = forbidden(request, error)
        except (InvalidInput, StaleSubmission) as error:
            status = 409 if isinstance(error, StaleSubmission) else 400
            if wants_json(request):
                response = JsonResponse({"error": str(error), "fields": error.errors if isinstance(error, FormErrors) else {}}, status=status)
            else:
                response = render(request, "games/community/error.html", {"error": str(error)}, status=status)
        except OperationalError as error:
            message = "Communities are busy. Please try again."
            response = database_busy_response(error, message=message, payload={"error": message} if wants_json(request) else None)
        add_never_cache_headers(response)
        patch_vary_headers(response, ("Accept", "Cookie", "X-Community-Fragment"))
        return response

    return wrapped


def page(request, query, parameter="page"):
    number = request.GET.get(parameter, "1")[:10]
    result = Paginator(query, PAGE_SIZE).get_page(number)
    query_string = request.GET.copy()
    if result.has_previous():
        query_string[parameter] = result.previous_page_number()
        result.previous_url = "?" + query_string.urlencode()
    if result.has_next():
        query_string[parameter] = result.next_page_number()
        result.next_url = "?" + query_string.urlencode()
    return result


def selection(request, key):
    value = request.GET.get(key, "")
    if value.isascii() and value.isdecimal() and len(value) <= 19 and 0 < int(value) <= 2**63 - 1:
        return int(value)
    return None


def search_term(request):
    return request.GET.get("q", "").strip()[:100]


def fragment(request, name, context):
    template = f"games/community/_{name}.html"
    if request.headers.get("X-Community-Fragment") == "1":
        list(messages.get_messages(request))
        return render(request, template, context)
    return render(request, "games/community/page.html", {**context, "community_fragment": template})


def done(request, message, destination, *, navigate=False):
    if wants_json(request):
        if navigate:
            messages.success(request, message)
        return JsonResponse({"message": message, "navigate": destination if navigate else ""})
    messages.success(request, message)
    return redirect(destination)


def cards_from_posts(rows):
    for record in rows:
        record.alias = demo_alias(record.author_id)
    return rows


def event_cards(rows):
    now = timezone.now()
    for event in rows:
        event.alias = demo_alias(event.organizer_id)
        game_art = asset_path(event.game.background_image) if event.game_id and event.game else ""
        event.cover = game_art or asset_path(event.community.cover_asset)
        event.display_state = event.get_event_status_display()
        if event.event_status == CommunityEvent.State.SCHEDULED:
            event.display_state = "Upcoming" if event.scheduled_at > now else "Date passed"
    return rows


def catalog(request):
    # Preserve old filtered bookmarks, including those without a scope.
    scope = request.GET.get("scope")
    if not request.GET and settings.COMMUNITY_DEMO.complete:
        scope = "games"
    mine, games_only = scope == "mine", scope == "games"
    search, city = search_term(request), request.GET.get("city", "")[:80]
    game, genre = selection(request, "game"), selection(request, "genre")
    if games_only:
        city, game, genre = "", None, None
    rows = page(request, catalog_communities(
        request.user.pk, mine=mine, games_only=games_only, search=search, city=city, game=game, genre=genre,
    ))
    for item in rows:
        item.cover = asset_path(item.game.background_image if item.game_id else item.cover_asset)
    return fragment(request, "catalog", {
        "communities": rows, "mine": mine, "search": search, "city": city,
        "games_only": games_only, "game_filter": game, "genre_filter": genre,
        **({} if games_only else catalog_filters()),
    })


def by_game(request, igdb_id):
    # The outer catalog may have changed since this isolated session started.
    if not 0 < igdb_id <= 2**31 - 1:
        raise Http404
    community = active_communities().select_related("game").filter(game__igdb_id=igdb_id).first()
    if not community:
        return fragment(request, "unavailable", {})
    return community_detail(request, community)


def detail(request, slug):
    return community_detail(request, community_by_slug(slug))


def community_detail(request, community):
    posts = visible_content(CommunityPost.objects.filter(community=community)).order_by("-created_at", "-pk")
    upcoming = visible_content(CommunityEvent.objects.filter(
        community__is_active=True, event_status=CommunityEvent.State.SCHEDULED, scheduled_at__gt=timezone.now(),
    )).select_related("community", "game").order_by("scheduled_at", "pk")
    if community.game_id:
        # City discussions and events retain their original moderation and membership rules.
        city_content = Q(game_id__in=related_game_ids(community.game), community__game__isnull=True)
        upcoming = upcoming.filter(Q(community=community) | city_content)
        related = visible_content(CommunityPost.objects.filter(
            city_content, community__is_active=True,
        )).select_related("community").order_by("-created_at", "-pk")
        return fragment(request, "game_community", {
            "community": community, "cover": asset_path(community.game.background_image),
            "membership": membership_for(community, request.user.pk),
            "posts": cards_from_posts(list(posts[:5])), "events": event_cards(list(upcoming[:3])),
            "elsewhere": related[:3],
        })
    upcoming = upcoming.filter(community=community)
    snapshot = snapshot_context(community, request.user.pk)
    return fragment(request, "detail", {
        "community": community, "cover": asset_path(community.cover_asset),
        "membership": membership_for(community, request.user.pk),
        "posts": cards_from_posts(list(posts[:3])), "events": event_cards(list(upcoming[:3])),
        **snapshot, **recommendations_context(community, request.user.pk, snapshot["popular_genres"]),
    })


def interests(request, slug):
    community = community_by_slug(slug)
    membership = membership_for(community, request.user.pk, required=True)
    search = search_term(request)
    saved = page(request, membership.communitygameinterest_set.select_related("game").order_by("game__title", "pk"))
    games = catalog_picker(search)
    selected = set()
    if games:
        selected_games = eligible_games().filter(pk__in=membership.communitygameinterest_set.values("game_id"))
        selected = {game.pk for game, _ in canonical_games(selected_games).values()}
    for game in games:
        game.selected = game.pk in selected
    return fragment(request, "interests", {"community": community, "search": search, "saved": saved, "games": games})


def discussions(request, slug):
    community = community_by_slug(slug)
    search, category = search_term(request), request.GET.get("category", "")
    rows = visible_content(CommunityPost.objects.filter(community=community))
    filter_games = eligible_games().filter(pk__in=rows.exclude(game_id=None).values("game_id")).order_by("title", "pk")[:100]
    game_filter = selection(request, "game")
    if game_filter:
        selected = eligible_games().filter(pk=game_filter).first()
        rows = rows.filter(game_id__in=related_game_ids(selected)) if selected else rows.none()
    if search:
        rows = rows.filter(Q(title__icontains=search) | Q(content__icontains=search))
    if category in CommunityPost.Category.values:
        rows = rows.filter(category=category)
    posts = cards_from_posts(page(request, rows.select_related("game").order_by("-created_at", "-pk")))
    membership = membership_for(community, request.user.pk)
    starter_search = request.GET.get("starter", "").strip()[:100]
    starter_games = catalog_picker(starter_search) if membership and not community.game_id else []
    post_form = PostForm(games=starter_games) if membership else None
    if post_form and community.game_id:
        post_form.fields.pop("game_id")
    return fragment(request, "discussions", {
        "community": community, "posts": posts, "search": search, "category": category,
        "categories": CommunityPost.Category.choices, "post_form": post_form,
        "starter_search": starter_search, "starter_games": starter_games,
        "filter_games": filter_games, "game_filter": game_filter,
        "starters": STARTERS, "report_form": ReportForm(),
    })


def discussion(request, slug, post_id):
    community = community_by_slug(slug)
    post = post_in(community, post_id)
    post.alias = demo_alias(post.author_id)
    query = visible_content(CommunityComment.objects.filter(post=post)).order_by("created_at", "pk")
    comments = cards_from_posts(page(request, query))
    membership = membership_for(community, request.user.pk)
    return fragment(request, "discussion", {
        "community": community, "post": post, "comments": comments, "membership": membership,
        "cover": asset_path(post.game.background_image) if post.game else "",
        "liked": CommunityPostLike.objects.filter(post=post, user=request.user).exists(),
        "comment_form": CommentForm() if membership else None, "report_form": ReportForm(),
    })


def contributions(request):
    memberships = CommunityMembership.objects.filter(user=request.user, community__is_active=True)
    posts = CommunityPost.objects.filter(author=request.user, removed_at__isnull=True).select_related("community")
    posts = posts.annotate(can_edit=Exists(memberships.filter(community_id=OuterRef("community_id"))))
    comments = CommunityComment.objects.filter(author=request.user, removed_at__isnull=True).select_related("post__community")
    comments = comments.annotate(can_edit=Exists(memberships.filter(community_id=OuterRef("post__community_id"))))
    own_events = CommunityEvent.objects.filter(organizer=request.user, removed_at__isnull=True)

    return fragment(request, "contributions", {
        "own_posts": page(request, posts.order_by("-created_at", "-pk"), "posts"),
        "own_comments": page(request, comments.order_by("-created_at", "-pk"), "comments"),
        "own_events": page(request, own_events.order_by("-created_at", "-pk"), "events"),
    })


def edit_content(request, slug, post_id, comment_id=None):
    community = community_by_slug(slug)
    membership_for(community, request.user.pk, required=True)
    if comment_id is None:
        record = own_content(CommunityPost, request.user, pk=post_id, community=community, removed_at__isnull=True)
        form = PostForm(instance=record)
        action = reverse("community:post_action", args=[slug, post_id, "edit"])
    else:
        post = post_in(community, post_id)
        record = own_content(CommunityComment, request.user, pk=comment_id, post=post, removed_at__isnull=True)
        form = CommentForm(instance=record)
        action = reverse("community:comment_action", args=[slug, post_id, comment_id, "edit"])
    return render(request, "games/community/edit.html", {"form": form, "community": community, "action": action})


def events(request, slug=None):
    community = community_by_slug(slug) if slug else None
    visible = visible_content(CommunityEvent.objects.filter(community__is_active=True))
    if community:
        visible = visible.filter(community=community)
    rows = visible
    category, period, game = request.GET.get("category", ""), request.GET.get("period", "upcoming"), selection(request, "game")
    now = timezone.now()
    if period == "upcoming":
        rows = rows.filter(event_status=CommunityEvent.State.SCHEDULED, scheduled_at__gt=now)
    elif period == "past":
        rows = rows.filter(scheduled_at__lte=now)
    elif period in {CommunityEvent.State.CANCELLED, CommunityEvent.State.COMPLETED}:
        rows = rows.filter(event_status=period)
    if category in CommunityEvent.Category.values:
        rows = rows.filter(category=category)
    if game:
        rows = rows.filter(game_id=game)
    filter_games = Game.objects.filter(pk__in=visible.exclude(game_id=None).values("game_id")).order_by("title", "pk")[:100]
    can_submit = community is not None and request.user.has_perm("games.add_communityevent")
    event_form = EventForm() if can_submit else None
    if can_submit and community.game_id:
        event_form.fields.pop("game_id")
    return fragment(request, "events", {
        "community": community,
        "events": event_cards(page(request, rows.select_related("community", "game").order_by("scheduled_at", "pk"))),
        "categories": CommunityEvent.Category.choices, "category": category, "period": period,
        "periods": (("upcoming", "Upcoming"), ("past", "Past dates"), ("completed", "Completed"),
                    ("cancelled", "Cancelled"), ("all", "All dates")),
        "filter_games": filter_games, "game_filter": game,
        "event_form": event_form,
        "event_game_choices": eligible_games().order_by("title", "pk")[:30] if can_submit else (),
    })


def event_detail(request, slug, event_id):
    community = community_by_slug(slug)
    event = event_in(community, event_id)
    event_cards([event])
    return fragment(request, "event", {"community": community, "event": event, "report_form": ReportForm()})


def asset(request, filename):
    from django.conf import settings
    if not ASSET_PATH.fullmatch("/games-demo-assets/" + filename):
        raise Http404
    path = settings.COMMUNITY_DEMO.assets / filename
    if not path.is_file():
        raise Http404
    return FileResponse(path.open("rb"), content_type="image/png")


def report(request, target):
    form = ReportForm(request.POST)
    if not form.is_valid():
        raise FormErrors(form)
    return submit_report(target, request.user, form.cleaned_data["category"])


def community_action(request, slug, action):
    destination = reverse("community:detail", args=[slug])

    def change():
        community = community_by_slug(slug)
        if action in {"join", "leave"}:
            return change_membership(community, request.user, action)
        if action == "post":
            return save_post(community, request.user, request.POST)
        if action == "event":
            submit_event(community, request.user, request.POST)
            return "Demo event submitted for moderation."
        raise Http404

    message = write_community(change)
    if action == "post":
        destination = reverse("community:discussions", args=[slug])
    elif action == "event":
        destination = reverse("community:events", args=[slug])
    return done(request, message, destination)


def game_action(request, slug, game_id, action):
    saving = action in {"save", "save-recommended"}
    destination = reverse("community:detail" if saving else "community:interests", args=[slug])

    def change():
        community = community_by_slug(slug)
        if saving:
            return plan_to_play(community, request.user, game_id, recommended=action == "save-recommended")
        if action in {"add", "remove"}:
            return change_interest(community, request.user, game_id, action)
        raise Http404

    return done(request, write_community(change), destination)


def post_action(request, slug, post_id, action):
    destination = reverse("community:discussion", args=[slug, post_id])

    def change():
        community = community_by_slug(slug)
        if action == "edit":
            post = own_content(CommunityPost, request.user, pk=post_id, community=community, removed_at__isnull=True)
            return save_post(community, request.user, request.POST, post=post)
        post = post_in(community, post_id)
        if action == "comment":
            return save_comment(community, post, request.user, request.POST)
        if action in {"like", "unlike"}:
            return change_like(community, post, request.user, action)
        if action == "report":
            return report(request, post)
        raise Http404

    message = write_community(change)
    if action == "edit":
        destination = reverse("community:contributions")
    return done(request, message, destination, navigate=action == "edit")


def comment_action(request, slug, post_id, comment_id, action):
    def change():
        community = community_by_slug(slug)
        post = post_in(community, post_id)
        if action == "edit":
            comment = own_content(CommunityComment, request.user, pk=comment_id, post=post, removed_at__isnull=True)
            return save_comment(community, post, request.user, request.POST, comment=comment)
        if action == "report":
            comment = visible_content(CommunityComment.objects.filter(pk=comment_id, post=post)).first()
            if comment:
                return report(request, comment)
        raise Http404

    message = write_community(change)
    destination = reverse("community:discussion", args=[slug, post_id])
    return done(request, message, destination, navigate=action == "edit")


def report_event(request, slug, event_id):
    def change():
        return report(request, event_in(community_by_slug(slug), event_id))

    return done(request, write_community(change), reverse("community:event_detail", args=[slug, event_id]))


def remove_own(request, kind, object_id):
    targets = {"post": CommunityPost, "comment": CommunityComment, "event": CommunityEvent}
    if kind not in targets:
        raise Http404

    def change():
        model = targets[kind]
        if model is CommunityEvent:
            record = model.objects.filter(pk=object_id, organizer=request.user).first()
            if record is None:
                raise Http404
        else:
            record = own_content(model, request.user, pk=object_id)
        remove_content(record)

    write_community(change)
    return done(request, "Content removed.", reverse("community:contributions"), navigate=True)
