"""Authenticated local game pages. No presentation worker or simulated users."""

import re
from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from .services.community_preview import community_overview
from functools import wraps
from uuid import uuid4
from django.core import signing
from django.utils import timezone
from requests import RequestException
from .services.catalog_identity import CatalogConflict, find_igdb_catalog_game, persist_igdb_catalog_game, write_catalog
from .services.game_communities import GROUP_SALT, STEAM_GROUP_SALT
from .models import Game, SteamIgdbIdentity, IgdbGameMetadata
from .services.catalog_identity import confirmed_steam_igdb_links, find_steam_catalog_game
from .services.steam import get_steam_game_by_id
from .services.steam_products import load_steam_products, non_game_product_type, remember_store_product
from .services.game_import import _steam_game_defaults
from .services.igdb import get_game_by_id, igdb_cover_url, query_igdb
from .services.game_import import igdb_game_defaults
from .services.metadata_enrichment import save_imported_metadata
from .services.igdb_recommendation_candidates import SEPARATE_GAME_TYPES, _steam_app_ids

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import OperationalError
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from django.core.exceptions import ValidationError
from .services.leadership import (Role, RulesForm, claim, current_role, note_activity, refresh_roles, release, reminders)
from .community_models import LeadershipNotice, ActivityParticipation, CommunityEvent
from .services import community_pulse as pulse
from .services.activity_choice import ACTIONS as CHOICE_ACTIONS, choose_activity, upcoming_activities
from .services.group_suggestions import hidden_key, suggest_groups
from .services.group_events import InvalidEvent, change_event, event_context
from .services.group_discussions import act, discussions, key
from .services.community_actions import FormErrors
from .community_forms import PostForm
from .community_models import Community, CommunityMembership, CommunityPostLike
from .community_views import page, search_term
from .http_errors import database_busy_response
from .services.community_access import local_game_access
from .services.community_actions import (
    InvalidInput, StaleSubmission, canonical_selection, change_membership, save_post, write_community,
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
            tables = community_tables("default")
            if not has_community_game(Community, "default", tables):
                return HttpResponse("Game communities require database update 0025.", status=503)
            if LeadershipNotice._meta.db_table not in tables:
                return HttpResponse("Game communities require database update 0026.", status=503)
            if ActivityParticipation._meta.db_table not in tables:
                return HttpResponse("Game communities require database update 0027.", status=503)
            if pulse.ActivityPreference._meta.db_table not in tables:
                return HttpResponse("Game communities require database update 0031.", status=503)
            return view(request, **kwargs)
        except OperationalError as error:
            return database_busy_response(error, message="Communities are busy. Please try again.")
    return checked


@local_only
@require_http_methods(["GET", "POST"])
def event_preferences(request):
    prefs = pulse.preferences(request.user)
    form = pulse.PreferenceForm(request.POST if request.method == "POST" else None, instance=prefs)
    if request.method == "POST":
        if request.POST.get("owner") != str(request.user.pk):
            raise PermissionDenied
        if form.is_valid():
            write_community(lambda: pulse.ActivityPreference.objects.update_or_create(
                user=request.user, defaults=form.cleaned_data,
            ))
            messages.success(request, "Event preferences saved.")
            return redirect("event_preferences")
    return render(request, "games/event_preferences.html", {"form": form})


def activity_index(request):
    term = search_term(request)
    kind = request.GET.get("kind")
    mine = request.GET.get("mine") == "1"
    joined = request.GET.get("joined") == "1"
    events = upcoming_activities(eligible_games(), request.user)
    city = "" if request.GET.get("format") == "online" else request.GET.get("city", "")
    if city in CommunityEvent.City.values:
        events = events.filter(city=city)
    else:
        city = ""
    personal = request.GET.get("picks") == "1" and not mine and not joined
    mode = request.GET.get("format")
    if mode == "online":
        events = events.filter(supervision=CommunityEvent.Supervision.ONLINE)
    elif mode == "local":
        events = events.filter(supervision=CommunityEvent.Supervision.FACILITATED)
    else:
        mode = ""
    if personal:
        events = pulse.recommended(events, pulse.preferences(request.user), request.user)
    if joined:
        events = events.filter(participating=True)
    elif mine:
        memberships = CommunityMembership.objects.filter(user=request.user)
        events = events.filter(community_id__in=memberships.values("community_id"))
    if kind == "challenge":
        events = events.exclude(challenge_goal="")
    elif kind == "event":
        events = events.filter(challenge_goal="")
    if term:
        events = events.filter(Q(title__icontains=term) | Q(game__title__icontains=term))
    return render(request, "games/game_groups.html", {
        "activity_index": True, "personal": personal, "mode": mode, "activities": page(request, events),
        "cities": CommunityEvent.City.choices, "city": city,
        "activity_mine": mine and not joined, "joined_only": joined, "kind": kind, "search": term,
    })


@local_only
@require_http_methods(["POST"])
def suggestion_choice(request):
    if request.POST.get("owner") != str(request.user.pk):
        raise PermissionDenied
    session_key = hidden_key(request.user)
    if request.POST.get("choice") == "restore":
        request.session.pop(session_key, None)
    elif request.POST.get("choice") == "hide":
        game = canonical_selection(key(request.POST, "game_id"))
        hidden = request.session.get(session_key, [])
        if game.pk not in hidden:
            request.session[session_key] = hidden + [game.pk]
    else:
        raise Http404
    destination = request.POST.get("destination")
    if destination == "home":
        return redirect(reverse("home") + "#suggestions")
    if destination == "suggested":
        return redirect(reverse("game_groups") + "?scope=suggested")
    return redirect("game_groups")


@local_only
@require_GET
def groups(request):
    if request.GET.get("scope") == "activities":
        return activity_index(request)
    mine = request.GET.get("scope") == "mine"
    suggested = request.GET.get("scope") == "suggested"
    hidden_picks = set(request.session.get(hidden_key(request.user), []))
    term = search_term(request)
    owner = request.headers.get("X-Group-Owner")
    if owner is not None and owner != str(request.user.pk):
        raise PermissionDenied
    joined = set(CommunityMembership.objects.filter(
        user=request.user, community__is_active=True, community__game__isnull=False,
    ).values_list("community__game_id", flat=True))
    source = eligible_games().only(
        "id", "igdb_id", "steam_id", "title", "genre", "release_year", "background_image",
    ).order_by("title", "pk")
    if term and not suggested:
        source = source.filter(title__icontains=term)
    if mine:
        # Keep Steam aliases so a search by their title can still find a joined game.
        source = source.filter(Q(pk__in=joined) | Q(steam_id__isnull=False, igdb_id__isnull=True))
    canonical = canonical_games(source).values()
    catalog = {g.pk: g for g, _ in canonical if g.title.strip()}
    hidden = set(Community.objects.filter(is_active=False).values_list("game_id", flat=True))
    rows = [g for g in catalog.values() if g.pk not in hidden and (not mine or g.pk in joined)]
    if not mine and (suggested or not term):
        identities = {g.pk: igdb for g, igdb in canonical}
        rows = suggest_groups(request.user, rows, joined, identities,
                              hidden=hidden_picks, limit=None if suggested else 6, picks_only=suggested)
        if suggested:
            rows = [g for g in rows if term.casefold() in g.title.casefold()]
    batch = page(request, rows)
    community_overview(batch.object_list)
    covers = dict(IgdbGameMetadata.objects.filter(
        igdb_id__in=[g.igdb_id for g in batch.object_list if g.igdb_id],
    ).values_list("igdb_id", "cover_image_id"))
    for game in batch.object_list:
        game.poster = igdb_cover_url(covers.get(game.igdb_id))
        if not game.poster and game.steam_id:
            game.poster = f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{game.steam_id}/library_600x900.jpg"
    template = "games/_group_cards.html" if owner else "games/game_groups.html"
    return render(request, template, {
        **reminders(request.user), "games": batch, "mine": mine, "suggested": suggested, "has_hidden": bool(hidden_picks), "search": term, "joined": joined,
    })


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
    if action in pulse.ACTIONS:
        return pulse.apply_action(row, game, user, request.POST)
    if action in CHOICE_ACTIONS:
        return choose_activity(row, game, user, request.POST)
    if action == "read_notice":
        LeadershipNotice.objects.filter(community=row, user=user).update(unread=False)
        return "Notice dismissed."
    if action == "start_trial":
        claim(row, user)
        return "You’re now the Trial Leader."
    if action == "resign":
        if current_role(row, user) == Role.MEMBER:
            raise PermissionDenied
        release(CommunityMembership.objects.get(community=row, user=user))
        return "You stepped down and remain a member."
    if action == "rules":
        if current_role(row, user) != Role.LEADER:
            raise PermissionDenied
        rules = RulesForm(request.POST)
        if not rules.is_valid():
            raise InvalidEvent(rules)
        row.welcome = rules.cleaned_data["welcome"]
        row.save(update_fields=["welcome"])
        return "Rules updated."
    if action == "post":
        result = save_post(row, user, request.POST, publish=True)
        note_activity(row, user)
        return result
    if action in ("create_event", "cancel_event", "claim"):
        return change_event(row, game, user, request.POST)
    result = act(row, game, user, request.POST)
    if action in ("comment", "pin", "unpin", "hide_spam", "approve", "reject", "uphold", "dismiss"):
        note_activity(row, user)
    return result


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
    refresh_roles(row, request.user)
    member = row and CommunityMembership.objects.filter(community=row, user=request.user).exists()
    owner = request.headers.get("X-Discussion-Owner")
    if owner is not None and owner != str(request.user.pk):
        raise PermissionDenied
    form = PostForm(request.POST if request.POST.get("action") == "post" else None)
    form.fields.pop("game_id")
    event_form = None
    if request.method == "POST" and request.POST.get("action") in pulse.ACTIONS:
        try:
            result = write_community(lambda: change(request, game))
        except InvalidEvent as error:
            messages.error(request, " ".join(str(m) for errors in error.form.errors.values() for m in errors))
            return redirect(request.path + "#activity-notice")
        except StaleSubmission as error:
            messages.error(request, str(error))
            return redirect(request.path + "#activity-notice")
        if request.POST["action"] == "start_recap":
            return redirect(f"{request.path}?topic={result.pk}#discussions")
        messages.success(request, result)
        return redirect(request.path + ("#events" if request.POST["action"] == "pulse_publish" else "#pulse"))
    if request.method == "POST" and request.POST.get("action") in (
        "create_event", "cancel_event", "claim", "start_trial", "resign", "rules", "read_notice",
    ):
        try:
            message = write_community(lambda: change(request, game))
        except InvalidEvent as error:
            event_form = error.form
        except StaleSubmission as error:
            return HttpResponse(str(error), status=409, content_type="text/plain")
        else:
            messages.success(request, message)
            return redirect(request.path + ("#leadership" if request.POST["action"] == "start_trial" else "#events"))
    elif request.method == "POST":
        if request.POST.get("action") in ("comment", "post") and not member:
            raise PermissionDenied
        try:
            result = write_community(lambda: change(request, game))
        except (FormErrors, ValidationError) as error:
            errors = ([msg for group in error.errors.values() for msg in group]
                      if isinstance(error, FormErrors) else error.messages)
            return HttpResponse(" ".join(errors), status=400, content_type="text/plain")
        except (InvalidInput, StaleSubmission) as error:
            return HttpResponse(str(error), status=409, content_type="text/plain")
        if owner is not None:
            if request.POST.get("action") in CHOICE_ACTIONS:
                return JsonResponse({"participating": request.POST["action"] == "join_activity"})
            if request.POST.get("action") in ("like", "unlike"):
                likes = CommunityPostLike.objects.filter(post_id=key(request.POST, "post_id"))
                return JsonResponse({"message": result, "liked": likes.filter(user=request.user).exists(), "likes": likes.count()})
            return JsonResponse({"message": result})
        messages.success(request, result)
        if "topic" in request.GET and request.POST.get("action") in ("comment", "like", "unlike", "report"):
            return redirect(request.path + "?topic=" + str(key(request.GET, "topic")) + "#discussions")
        return redirect("game_group", game.pk)
    community_overview([game])
    game.banner_app_id = game.steam_id
    if not game.banner_app_id and game.igdb_id:
        candidates = SteamIgdbIdentity.objects.filter(
            metadata_id=game.igdb_id, status=SteamIgdbIdentity.Status.MATCHED,
        ).values_list("steam_app_id", flat=True)
        links = confirmed_steam_igdb_links(set(candidates))
        if len(links) == 1:
            game.banner_app_id = next(iter(links))
    context = discussions(row, game, request.user, request.GET, lambda items: page(request, items))
    context_events = event_context(row, game, request.user, member, event_form)
    draft = request.GET.get("discuss", "")
    if member and request.method == "GET" and draft.isascii() and draft.isdigit() and len(draft) <= 19:
        activity = next((e for e in context_events["upcoming_events"] if e.pk == int(draft)), None)
        if activity:
            form.initial.update(title=activity.title, category="discussions")
            form.fields["content"].widget.attrs["autofocus"] = True
            context["activity_draft"] = True
    if isinstance(event_form, RulesForm):
        context["rules_form"] = event_form
    return render(request, "games/game_groups.html", {
        "selected": game, "member": member, "pulse": pulse.poll(row, request.user) if member else None, "form": form,
        **context_events, **context,
    }, status=400 if event_form is not None else 200)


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

@local_only
@require_GET
def group_art(request, game_id):
    """Look up artwork only, without modifying catalog identities."""
    game = get_object_or_404(eligible_games(), pk=game_id)
    if not game.igdb_id or Community.objects.filter(game=game, is_active=False).exists():
        raise Http404
    if not settings.IGDB_CLIENT_ID or not settings.IGDB_CLIENT_SECRET:
        return JsonResponse({})
    key = f"groups:art:v1:{game.igdb_id}"
    cached = cache.get(key)
    if cached is not None:
        return JsonResponse(cached)
    if not cache.add(key + ":lock", True, 30):
        return JsonResponse({})
    result = {}
    try:
        rows = query_igdb("games", f"""
            fields id,external_games.uid,external_games.external_game_source.name,artworks.image_id;
            where id = {game.igdb_id}; limit 1;
        """)
        if len(rows) == 1 and rows[0].get("id") == game.igdb_id:
            row = rows[0]
            ids = _steam_app_ids(row.get("external_games"))
            if len(ids) == 1 and ids[0] < 2**32:
                result["steam"] = ids[0]
            for image in row.get("artworks") or []:
                code = image.get("image_id") if isinstance(image, dict) else None
                if isinstance(code, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", code):
                    result["art"] = code
                    break
    except (RequestException, ValueError, TypeError, AttributeError, KeyError):
        pass
    cache.set(key, result, 86400 if result else 300)
    return JsonResponse(result)
