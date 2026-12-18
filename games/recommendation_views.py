from hashlib import sha256
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import OperationalError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.vary import vary_on_headers
from requests import RequestException

from .http_errors import LIBRARY_BUSY, database_busy_response
from .models import Game, LibraryEntry, Review, SteamIgdbIdentity, SteamOwnedGame
from .services.game_communities import external_group_url
from .services.game_details import game_genre_names
from .services.catalog_identity import CatalogConflict, igdb_catalog_candidates, resolve_igdb_catalog_game
from .services.community_access import demo_viewer, visible_game_cover
from .services.igdb_recommendation_candidates import RecommendationDetailsUnavailable, recommendation_game_details
from .services.library_entries import add_igdb_recommendation
from .services.recommendation_ranking import rank_recommendations
from .services.retry_after import provider_retry_seconds


ADD_TOKEN_SALT = "gamehub.recommended-game"
ADD_TOKEN_MAX_AGE = 60 * 60
DETAIL_TOKEN_SALT = "gamehub.recommended-game-details"
DETAIL_TOKEN_MAX_AGE = 60 * 60
LIBRARY_REVISION_HEADER = "X-GameHub-Library-Revision"
FEATURE_LABELS = {
    "preferred_genres": ("genre", "genres"),
    "preferred_themes": ("theme", "themes"),
    "preferred_game_modes": ("game mode", "game modes"),
    "preferred_keywords": ("keyword", "keywords"),
}


def _activity_revision(user):
    entries = list(LibraryEntry.objects.filter(user=user).order_by("game_id").values_list("game_id", "status"))
    ratings = list(Review.objects.filter(user=user).order_by("game_id").values_list("game_id", "rating"))
    steam_games = list(
        SteamOwnedGame.objects.filter(steam_account__user=user, steam_app_id__gt=0)
        .order_by("steam_app_id").values_list("steam_app_id", "game_id", "playtime_minutes")
    )
    return sha256(repr((user.pk, entries, ratings, steam_games)).encode()).hexdigest()


def _source_titles(user, items):
    source_ids = {
        igdb_id for item in items for reason in item.reasons for igdb_id in reason.source_igdb_ids
    }
    if not source_ids:
        return {}
    titles = {}
    rows = Game.objects.filter(igdb_id__in=source_ids).order_by("pk").values_list("igdb_id", "title")
    for igdb_id, title in rows:
        titles.setdefault(igdb_id, title)
    missing = source_ids - titles.keys()
    if not missing:
        return titles
    confirmed = dict(SteamIgdbIdentity.objects.filter(
        metadata_id__in=missing, status=SteamIgdbIdentity.Status.MATCHED,
    ).values_list("steam_app_id", "metadata_id"))
    if confirmed:
        for app_id, title in Game.objects.filter(steam_id__in=confirmed, igdb_id__isnull=True).order_by(
            "steam_id",
        ).values_list("steam_id", "title"):
            titles.setdefault(confirmed[app_id], title)
        for app_id, title in SteamOwnedGame.objects.filter(
            steam_account__user=user, steam_app_id__in=confirmed,
        ).order_by("steam_app_id").values_list("steam_app_id", "name"):
            titles.setdefault(confirmed[app_id], title)
    return titles


def _reason_text(item, titles, *, demo_access=False):
    features = [reason for reason in item.reasons if reason.code in FEATURE_LABELS]
    if not features:
        return None

    reason = next((feature for feature in features if feature.established), features[0])
    singular, plural = FEATURE_LABELS[reason.code]
    anchor_id = next((igdb_id for igdb_id in reason.source_igdb_ids if igdb_id in titles), None)
    if reason.labels:
        names = ", ".join(reason.labels)
        if reason.established:
            secondary = next(
                (other for other in features if other is not reason and other.established and other.labels), None,
            )
            text = f"Matches your preferred {plural} ({names})"
            if secondary:
                text += f" and {FEATURE_LABELS[secondary.code][1]} ({', '.join(secondary.labels)})"
            text += "."
        else:
            text = f"Matches a {singular} from your gaming history ({names})."
    elif anchor_id is not None:
        secondary = next(
            (other for other in features if other is not reason and other.established and anchor_id in other.source_igdb_ids),
            None,
        )
        match = f"a {singular}"
        if secondary:
            match += f" and a {FEATURE_LABELS[secondary.code][0]}"
        text = f"Shares {match} with {titles[anchor_id]}."
    else:
        text = f"Matches a {singular} from your gaming history."

    similar_id = next(
        (igdb_id for other in item.reasons if other.code.startswith("similar_to_")
         for igdb_id in other.source_igdb_ids if igdb_id in titles),
        None,
    )
    if similar_id is not None:
        if similar_id == anchor_id and not reason.labels:
            if demo_access:
                return f"{text} The demo catalog also lists it as similar."
            return f"{text} IGDB also lists it as similar."
        return f"{text} Similar to {titles[similar_id]}."
    return text


def _card_data(item, user, titles, personalized, demo_access=False):
    target = item.add_to_library
    local = target.kind == "gamehub"
    token_data = [user.pk, target.id, item.steam_app_ids]
    if local:
        details_url = reverse("game_detail", args=[target.id])
    else:
        ticket = signing.dumps(token_data, salt=DETAIL_TOKEN_SALT)
        details_url = reverse("recommended_igdb_details", args=[target.id]) + "?" + urlencode({"ticket": ticket})
    return {
        "title": item.title,
        "cover": visible_game_cover(item.cover, demo_access),
        "genres": item.genres,
        "release_year": item.release_year,
        "source": item.source,
        "match_score": item.match_score if personalized else None,
        "reason": _reason_text(item, titles, demo_access=demo_access) if personalized else None,
        "game_url": details_url,
        "add_url": reverse("add_to_library" if local else "add_recommended_igdb_game", args=[target.id]),
        "add_token": None if local else signing.dumps(token_data, salt=ADD_TOKEN_SALT),
    }


@never_cache
@vary_on_headers("X-GameHub-Account", LIBRARY_REVISION_HEADER)
@require_GET
def recommendation_data(request):
    page_account = request.headers.get("X-GameHub-Account")
    if not request.user.is_authenticated or (page_account is not None and page_account != str(request.user.pk)):
        return JsonResponse({"error": "Sign in to see recommendations."}, status=401)

    revision = None
    if page_account is not None:
        revision = _activity_revision(request.user)
        if revision == request.headers.get(LIBRARY_REVISION_HEADER):
            return HttpResponse(status=204, headers={LIBRARY_REVISION_HEADER: revision})

    result = rank_recommendations(request.user)
    personalized = result.mode == "personalized"
    titles = _source_titles(request.user, result.items) if personalized else {}
    demo_access = demo_viewer(request)
    response = JsonResponse({
        "mode": result.mode,
        "items": [_card_data(item, request.user, titles, personalized, demo_access) for item in result.items],
    })
    if revision is not None:
        response[LIBRARY_REVISION_HEADER] = revision
    return response


def _details_error(request, status, title, description, *, retry_after=None):
    response = render(request, "games/error_page.html", {
        "status": status, "title": title, "description": description,
    }, status=status)
    if retry_after is not None:
        response["Retry-After"] = str(retry_after)
    return response


def _is_recommendation_target(target, user, igdb_id):
    return (
        isinstance(target, list) and len(target) == 3
        and target[:2] == [user.pk, igdb_id] and isinstance(target[2], list)
    )


@never_cache
@vary_on_headers("Accept")
@require_GET
@login_required
def recommended_igdb_details(request, igdb_id):
    wants_status = request.get_preferred_type(("text/html", "application/json")) == "application/json"
    if not 0 < igdb_id <= 2**63 - 1:
        return _details_error(request, 404, "Game not found", "This recommended game is unavailable.")
    try:
        target = signing.loads(request.GET.get("ticket", ""), salt=DETAIL_TOKEN_SALT, max_age=DETAIL_TOKEN_MAX_AGE)
    except signing.BadSignature:
        target = None
    if not _is_recommendation_target(target, request.user, igdb_id):
        if wants_status:
            return JsonResponse({"error": "Refresh your recommendations to get a new link."}, status=403)
        return _details_error(request, 403, "Recommendation link unavailable",
                              "Return to Home to refresh your recommendations.")

    now = timezone.now()
    candidates = igdb_catalog_candidates((igdb_id,), now=now)
    game = resolve_igdb_catalog_game(igdb_id, candidates, for_display=True, now=now)
    if wants_status:
        saved = game is not None and LibraryEntry.objects.filter(user=request.user, game=game).exists()
        return JsonResponse({
            "saved": saved,
            "details_url": reverse("game_detail", args=[game.pk]) if saved else None,
        })
    if game is not None:
        return redirect("game_detail", game_id=game.pk)

    try:
        details = recommendation_game_details(igdb_id)
    except RecommendationDetailsUnavailable as error:
        return _details_error(request, 503, "Game details temporarily unavailable",
                              "Please try again later.", retry_after=error.retry_after)
    if details is None:
        return _details_error(request, 404, "Game not found", "This recommended game is unavailable.")
    response = render(request, "games/game_detail.html", {
        "game": details,
        "game_genres": game_genre_names(details.get("genre")),
        "recommendation_preview": True,
        "game_community_url": external_group_url(request, igdb_id, details["title"]),
        "recommendation_add_url": reverse("add_recommended_igdb_game", args=[igdb_id]),
        "recommendation_add_token": signing.dumps(target, salt=ADD_TOKEN_SALT),
        "recommendation_status_url": request.path + "?" + urlencode({"ticket": request.GET["ticket"]}),
        "recommendation_login_url": reverse("login", query={"next": request.get_full_path()}),
    })
    response["Referrer-Policy"] = "no-referrer"
    return response


@never_cache
@require_POST
def add_recommended_igdb_game(request, igdb_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to add games to your library."}, status=401)
    if not 0 < igdb_id <= 2**63 - 1:
        return JsonResponse({"error": "Invalid game identifier."}, status=400)

    token = request.POST.get("token", "")
    try:
        target = signing.loads(token, salt=ADD_TOKEN_SALT, max_age=ADD_TOKEN_MAX_AGE)
    except signing.SignatureExpired:
        return JsonResponse({"code": "token_expired", "error": "This recommendation expired."}, status=403)
    except signing.BadSignature:
        target = None
    if not _is_recommendation_target(target, request.user, igdb_id):
        return JsonResponse({
            "code": "token_invalid",
            "error": "This recommendation is unavailable for your account.",
        }, status=403)

    try:
        entry, created = add_igdb_recommendation(request.user, igdb_id, steam_app_ids=target[2])
    except CatalogConflict:
        return JsonResponse({"error": "The catalog identity needs review."}, status=409)
    except OperationalError as error:
        return database_busy_response(error, payload={"code": "library_busy", "error": LIBRARY_BUSY})
    except (RequestException, ValueError, TypeError, KeyError) as error:
        response = JsonResponse({
            "code": "provider_unavailable",
            "error": "Unable to add the game right now. Please try again.",
        }, status=503)
        if (delay := provider_retry_seconds(error, timezone.now())) is not None:
            response["Retry-After"] = str(delay)
        return response
    if entry is None:
        return JsonResponse({"error": "This game could not be found on IGDB."}, status=404)
    return JsonResponse({
        "success": True,
        "created": created,
        "details_url": reverse("game_detail", args=[entry.game_id]),
        "message": "Game added to library." if created else "Game is already in your library.",
    })
