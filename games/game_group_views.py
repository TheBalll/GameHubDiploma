"""Authenticated local game pages. No presentation worker or simulated users."""

from functools import wraps
from uuid import uuid4
from django.core import signing
from django.utils import timezone
from requests import RequestException
from .services.catalog_identity import CatalogConflict, find_igdb_catalog_game, persist_igdb_catalog_game, write_catalog
from .services.game_communities import GROUP_SALT, STEAM_GROUP_SALT
from .models import Game, SteamIgdbIdentity
from .services.catalog_identity import find_steam_catalog_game
from .services.steam import get_steam_game_by_id
from .services.steam_products import load_steam_products, non_game_product_type, remember_store_product
from .services.game_import import _steam_game_defaults
from .services.igdb import get_game_by_id
from .services.game_import import igdb_game_defaults
from .services.metadata_enrichment import save_imported_metadata
from .services.igdb_recommendation_candidates import SEPARATE_GAME_TYPES

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import OperationalError
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .community_forms import PostForm
from .community_models import Community, CommunityMembership, CommunityPost, Moderation
from .community_views import page, search_term
from .http_errors import database_busy_response
from .services.community_access import local_game_access
from .services.community_actions import (
    InvalidInput, StaleSubmission, canonical_selection, change_membership, moderate_content, save_post, write_community,
)
from .services.community_catalog import canonical_games, eligible_games
from .services.community_references import community_tables, has_community_game


def local_only(view):
    @never_cache
    @wraps(view)
    def checked(request, **kwargs):
        if not local_game_access(request):
            raise Http404
        try:
            if not has_community_game(Community, "default", community_tables("default")):
                return HttpResponse("Game communities require database update 0025.", status=503)
            return view(request, **kwargs)
        except OperationalError as error:
            return database_busy_response(error, message="Communities are busy. Please try again.")
    return checked


@local_only
@require_GET
def groups(request):
    mine = request.GET.get("scope") == "mine"
    term = search_term(request)
    source = eligible_games().only(
        "id", "igdb_id", "steam_id", "title", "genre", "release_year", "background_image",
    ).order_by("title", "pk")
    if term:
        source = source.filter(title__icontains=term)
    catalog = {g.pk: g for g, _ in canonical_games(source).values() if g.title.strip()}
    hidden = set(Community.objects.filter(is_active=False).values_list("game_id", flat=True))
    joined = set(CommunityMembership.objects.filter(
        user=request.user, community__is_active=True, community__game__isnull=False,
    ).values_list("community__game_id", flat=True))
    rows = [g for g in catalog.values() if g.pk not in hidden and (not mine or g.pk in joined)]
    owner = request.headers.get("X-Group-Owner")
    if owner is not None and owner != str(request.user.pk):
        raise PermissionDenied
    template = "games/_group_cards.html" if owner else "games/game_groups.html"
    return render(request, template, {
        "games": page(request, rows), "mine": mine, "search": term, "joined": joined,
    })


def can_review(user):
    return user.is_staff and user.has_perm("games.change_communitypost")


def change(request, game):
    user = get_object_or_404(get_user_model(), pk=request.user.pk, is_active=True)
    if canonical_selection(game.pk).pk != game.pk:
        raise StaleSubmission("The catalog changed. Reopen this game.")
    action = request.POST.get("action")
    row = Community.objects.filter(game=game).first()
    if row and not row.is_active:
        raise Http404
    if action == "join":
        if not row:
            row = Community.objects.create(game=game, slug=f"game-{uuid4().hex}", name=game.title[:120],
                                           description=f"Discussions about {game.title}.")
        return change_membership(row, user, action)
    if not row:
        raise Http404
    if action == "leave":
        return change_membership(row, user, action)
    if action == "post":
        return save_post(row, user, request.POST)
    if action in ("approve", "reject") and can_review(user):
        key = request.POST.get("post_id", "")
        if not (key.isascii() and key.isdecimal() and len(key) <= 19 and 0 < int(key) < 2**63):
            raise Http404
        post = get_object_or_404(CommunityPost, pk=int(key), community=row, game=game,
                                 moderation_status=Moderation.PENDING, removed_at=None)
        if request.POST.get("revision") != post.updated_at.isoformat():
            raise StaleSubmission("The discussion changed. Refresh and try again.")
        status = Moderation.APPROVED if action == "approve" else Moderation.REJECTED
        moderate_content(post, user, status, post.updated_at)
        return "Discussion reviewed."
    raise PermissionDenied


@local_only
@require_http_methods(["GET", "POST"])
def group(request, game_id):
    if not 0 < game_id <= 2**63 - 1:
        raise Http404
    game = canonical_selection(game_id)
    if not game.title.strip():
        raise Http404
    if game.pk != game_id:
        if request.method == "POST":
            raise Http404
        return redirect("game_group", game.pk)
    row = Community.objects.filter(game=game).first()
    if row and not row.is_active:
        raise Http404
    member = row and CommunityMembership.objects.filter(community=row, user=request.user).exists()
    form = PostForm(request.POST if request.POST.get("action") == "post" else None)
    form.fields.pop("game_id")
    if request.method == "POST" and (not form.is_bound or form.is_valid()):
        try:
            result = write_community(lambda: change(request, game))
        except (InvalidInput, StaleSubmission) as error:
            return HttpResponse(str(error), status=409, content_type="text/plain")
        messages.success(request, result)
        return redirect("game_group", game.pk)
    review = can_review(request.user)
    allowed = Q(moderation_status=Moderation.APPROVED) | Q(author=request.user)
    if review:
        allowed |= Q(moderation_status=Moderation.PENDING)
    posts = CommunityPost.objects.filter(allowed, community=row, game=game, removed_at=None).order_by("-created_at", "-pk")
    return render(request, "games/game_groups.html", {
        "selected": game, "member": member, "form": form, "posts": page(request, posts), "review": review,
    }, status=400 if form.is_bound else 200)


def steam_target(app_id):
    product = load_steam_products([app_id]).get(app_id)
    if non_game_product_type(product):
        raise Http404
    game, igdb_id = find_steam_catalog_game(app_id)
    if not game and not igdb_id and SteamIgdbIdentity.objects.filter(
        pk=app_id, status=SteamIgdbIdentity.Status.MATCHED,
    ).exists():
        raise CatalogConflict("Steam mapping needs a refresh.")
    return game, igdb_id


def join_steam(request, app_id, preview):
    existing, _ = steam_target(app_id)
    if request.method == "GET":
        return redirect("game_group", existing.pk) if existing else preview()

    started = timezone.now()
    data = None
    if not existing:
        try:
            data = get_steam_game_by_id(app_id)
            if data is None:
                return preview("This game is unavailable.", 404)
            if (not isinstance(data, dict) or type(data.get("steam_appid")) is not int
                    or data["steam_appid"] != app_id or not isinstance(data.get("name"), str)
                    or not data["name"].strip()):
                raise ValueError
            if data.get("type") != "game":
                return preview("Only full Steam games have communities.", 404)
            defaults = _steam_game_defaults(data)
        except (RequestException, ValueError, TypeError):
            return preview("Could not verify this game with Steam. Try again later.", 503)

    def join():
        game, igdb_id = steam_target(app_id)
        if not game:
            if data is None:
                raise CatalogConflict
            remember_store_product(app_id, data, started)
            game = Game.objects.create(steam_id=app_id, igdb_id=igdb_id, **defaults)
        game = canonical_selection(game.pk)
        change(request, game)
        return game.pk

    return redirect("game_group", write_catalog(join))


@local_only
@require_http_methods(["GET", "POST"])
def external(request, igdb_id=None, steam_id=None):
    """Only explicit membership requests may import an external game."""
    steam = steam_id is not None
    provider = "Steam" if steam else "IGDB"

    def preview(title, error="", status=200):
        response = render(request, "games/external_group.html", {"title": title, "provider": provider, "error": error, "response_status": status}, status=status)
        response["Referrer-Policy"] = "same-origin"
        return response

    try:
        owner, key, title = signing.loads(request.GET.get("ticket", ""), salt=STEAM_GROUP_SALT if steam else GROUP_SALT, max_age=900)
    except (signing.BadSignature, ValueError, TypeError):
        return preview("Game Community", "This link expired. Open the game again.", 403)
    if owner != request.user.pk or key != (steam_id if steam else igdb_id) or not 0 < key < (2**32 if steam else 2**63):
        raise PermissionDenied
    if request.method == "POST" and request.POST.get("action") != "join":
        raise PermissionDenied
    try:
        if steam:
            return join_steam(request, steam_id, lambda *args: preview(title, *args))
        existing = find_igdb_catalog_game(igdb_id)
        if request.method == "GET":
            if existing:
                return redirect("game_group", existing.pk)
            return preview(title)
        started = timezone.now()
        data = defaults = None
        if not existing:
            try:
                data = get_game_by_id(igdb_id)
                if not data:
                    return preview(title, "This game is no longer available.", 404)
                if type(data.get("id")) is not int or data["id"] != igdb_id:
                    raise ValueError
                kind = (data.get("game_type") or {}).get("type", "").strip().casefold()
                if kind in SEPARATE_GAME_TYPES:
                    return preview(title, "This product has no game community.", 404)
                defaults = igdb_game_defaults(data)
            except (RequestException, ValueError, TypeError, AttributeError, KeyError):
                return preview(title, "Could not verify this game with IGDB. Try again later.", 503)

        def join():
            game, created = persist_igdb_catalog_game(igdb_id, defaults)
            if not game:
                raise CatalogConflict
            if created:
                save_imported_metadata([data], started)
            change(request, game)
            return game.pk

        return redirect("game_group", write_catalog(join))
    except (CatalogConflict, StaleSubmission):
        return preview(title, "The game identity needs review. No membership was created.", 409)
