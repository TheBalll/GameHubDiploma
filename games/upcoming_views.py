from datetime import UTC, date

from django import forms
from django.core import signing
from django.db import OperationalError

from .http_errors import LIBRARY_BUSY, database_busy_response
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from requests import RequestException

from .models import LibraryEntry, SteamIgdbIdentity
from .services.library_entries import add_igdb_game_to_library, catalog_game_ids_for_igdb
from .services.catalog_identity import CatalogConflict
from .services.upcoming_catalog import (
    ANNOUNCED_SORTS,
    MAX_PAGE,
    PAGE_SIZE,
    PERIODS,
    PREVIEW_SIZE,
    SORTS,
    CatalogChanged,
    CatalogUnavailable,
    get_cached_catalog,
    release_month_choices,
    select_catalog,
)
from .services.upcoming_games import MAX_STEAM_APP_ID
from .services.community_access import demo_runtime


MAX_IGDB_ID = 2**63 - 1
ADD_TOKEN_SALT = "gamehub.upcoming.add-to-library"
ADD_TOKEN_MAX_AGE = 15 * 60


class UpcomingQuery(forms.Form):
    q = forms.CharField(required=False, max_length=120)
    genre = forms.CharField(required=False, max_length=100)
    platform = forms.IntegerField(required=False, min_value=1, max_value=MAX_IGDB_ID)
    igdb_id = forms.IntegerField(required=False, min_value=1, max_value=MAX_IGDB_ID)
    period = forms.ChoiceField(required=False, choices=PERIODS)
    month = forms.RegexField(required=False, regex=r"\A[0-9]{4}-(?:0[1-9]|1[0-2])\Z", max_length=7)
    sort = forms.ChoiceField(required=False, choices=SORTS)
    mode = forms.ChoiceField(required=False, choices=(
        ("catalog", "Catalog"), ("preview", "Preview"), ("announced", "Announced"),
    ))
    page = forms.IntegerField(required=False, min_value=1, max_value=MAX_PAGE)
    version = forms.RegexField(required=False, regex=r"\A[0-9a-f]{32}\.[0-9]{4}-[0-9]{2}-[0-9]{2}\Z", max_length=43)

    def clean_month(self):
        value = self.cleaned_data["month"]
        if value:
            try:
                return date.fromisoformat(f"{value}-01")
            except ValueError as error:
                raise forms.ValidationError("Invalid release month.") from error
        return None

    def clean_version(self):
        version = self.cleaned_data["version"]
        if version:
            try:
                date.fromisoformat(version.split(".", 1)[1])
            except ValueError as error:
                raise forms.ValidationError("Invalid catalog version.") from error
        return version

    def clean(self):
        data = super().clean()
        if any(key not in self.fields or len(values) != 1 for key, values in self.data.lists()):
            raise forms.ValidationError("Unknown or repeated query parameters.")
        page = data.get("page") or 1
        if page > 1 and not data.get("version"):
            self.add_error("version", "A catalog version is required for the next page.")
        if page > 1 and data.get("mode") == "preview":
            self.add_error("page", "The preview has only one page.")
        if page > 1 and data.get("igdb_id") is not None:
            self.add_error("page", "An individual game has only one page.")
        if data.get("mode") == "announced":
            if data.get("month") or data.get("period"):
                raise forms.ValidationError("Announced games have no release period yet.")
            if data.get("sort") and data["sort"] not in dict(ANNOUNCED_SORTS):
                self.add_error("sort", "Choose a title order for announced games.")
        return data


@require_GET
@ensure_csrf_cookie
def upcoming(request):
    today = timezone.now().astimezone(UTC).date()
    announced = request.GET.get("mode") == "announced"
    return render(request, "games/upcoming.html", {
        "announced": announced,
        "periods": PERIODS,
        "release_months": [] if announced else list(release_month_choices(today)),
    })


def _steam_store_urls(games, shared_steam_ids):
    igdb_ids = [game.igdb_id for game in games]
    candidates = {app_id for game in games for app_id in game.steam_app_ids}
    statuses = SteamIgdbIdentity.Status
    rows = SteamIgdbIdentity.objects.filter(
        Q(metadata_id__in=igdb_ids, status=statuses.MATCHED) | Q(steam_app_id__in=candidates),
        steam_app_id__lte=MAX_STEAM_APP_ID,
    ).values_list("metadata_id", "steam_app_id", "status")
    confirmed = {}
    checked = {}
    for igdb_id, app_id, status in rows:
        checked[app_id] = igdb_id, status
        if status == statuses.MATCHED:
            confirmed.setdefault(igdb_id, []).append(app_id)

    urls = {}
    for game in games:
        known = confirmed.get(game.igdb_id, ())
        # Several store IDs or conflicting claims can refer to distinct editions.
        app_ids = set(known).union(game.steam_app_ids)
        if len(app_ids) != 1:
            continue
        app_id, = app_ids
        mapped_id, status = checked.get(app_id, (None, None))
        if status in (statuses.AMBIGUOUS, statuses.CONFLICT) or (
            status == statuses.MATCHED and mapped_id != game.igdb_id
        ):
            continue
        if known or app_id not in shared_steam_ids:
            urls[game.igdb_id] = f"https://store.steampowered.com/app/{app_id}/"
    return urls


def _card_data(game, user, game_id, library_status, steam_store_url, *, announced=False):
    if game_id is not None:
        details = {"kind": "local", "method": "GET", "url": reverse("game_detail", args=[game_id])}
    elif user.is_authenticated:
        details = {"kind": "import", "method": "POST", "url": reverse("import_igdb_game", args=[game.igdb_id])}
    elif game.igdb_url:
        details = {"kind": "igdb", "method": "GET", "url": game.igdb_url}
    else:
        details = None

    if not user.is_authenticated:
        destination = reverse("upcoming", query={"mode": "announced"} if announced else None)
        library = {"kind": "sign_in", "method": "GET", "url": reverse("login", query={"next": destination})}
    elif game_id is not None:
        library = {"kind": "local", "method": "POST", "url": reverse("add_to_library", args=[game_id])}
    else:
        library = {
            "kind": "external",
            "method": "POST",
            "url": reverse("add_upcoming_igdb_game", args=[game.igdb_id]),
            "token": signing.dumps([user.pk, game.igdb_id], salt=ADD_TOKEN_SALT),
        }

    release = game.primary_release
    platforms = game.platforms
    return {
        "game_id": game_id,
        "igdb_id": game.igdb_id,
        "title": game.title,
        "cover_url": game.cover_url,
        "background_url": game.background_url,
        "steam_store_url": steam_store_url,
        "genres": game.genres,
        "platforms": [{"id": platform.id, "name": platform.name} for platform in platforms],
        "release": {
            "platform_id": release.platform.id,
            "platform_name": release.platform.name,
            "region": release.region,
            "display_date": release.window.display_date,
            "precision": release.window.precision,
            "start": release.window.start,
            "end": release.window.end,
            "countdown_days": release.countdown_days,
            "kind": release.kind,
        },
        "details_action": details,
        "library_action": library,
        "library_status": library_status,
    }


@never_cache
@require_GET
def upcoming_data(request):
    form = UpcomingQuery(request.GET)
    if not form.is_valid():
        return JsonResponse({"status": "invalid_query", "errors": form.errors.get_json_data()}, status=400)
    demo = demo_runtime(request)
    if demo and not getattr(demo, "complete", False):
        return JsonResponse({"status": "offline_demo"})
    data = form.cleaned_data
    announced = data["mode"] == "announced"
    try:
        read = get_cached_catalog(version=data["version"] or None, announced=announced)
    except CatalogChanged:
        return JsonResponse({"status": "catalog_changed", "restart": True}, status=409)
    except CatalogUnavailable as error:
        return JsonResponse(
            {"status": "unavailable", "error": "Upcoming games are temporarily unavailable."},
            status=503, headers={"Retry-After": str(error.retry_after)},
        )

    preview = data["mode"] == "preview"
    default_sort = "title_asc" if announced else ("most_anticipated" if preview else "date_asc")
    filters = {
        "q": data["q"], "genre": data["genre"], "platform": data["platform"],
        "period": "" if announced else data["period"] or "next_12_months",
        "sort": data["sort"] or default_sort,
        "month": data["month"],
    }
    catalog = select_catalog(read, **filters, igdb_id=data["igdb_id"], preview=preview, announced=announced)
    page = data["page"] or 1
    page_size = PREVIEW_SIZE if preview else PAGE_SIZE
    start, stop = (page - 1) * page_size, page * page_size
    games = catalog.items[start:stop]
    has_more = not preview and stop < len(catalog.items)

    igdb_ids = [game.igdb_id for game in games]
    local = catalog_game_ids_for_igdb(igdb_ids)
    steam_urls = _steam_store_urls(games, read.snapshot.catalog.shared_steam_ids)
    statuses = {}
    if request.user.is_authenticated and local:
        statuses = dict(LibraryEntry.objects.filter(
            user=request.user, game_id__in=local.values(),
        ).values_list("game_id", "status"))
    cards = [
        _card_data(
            game, request.user, local.get(game.igdb_id), statuses.get(local.get(game.igdb_id)),
            steam_urls.get(game.igdb_id), announced=announced,
        )
        for game in games
    ]
    return JsonResponse({
        "status": "ok" if cards else "empty",
        "items": cards,
        "filters": {**filters, "month": data["month"].isoformat()[:7] if data["month"] else ""},
        "available_filters": catalog.filters,
        "total": len(catalog.items),
        "has_interest": any(game.igdb_id in read.snapshot.scores for game in catalog.items),
        "pagination": {
            "page": page, "page_size": page_size, "has_more": has_more,
            "next_page": page + 1 if has_more else None,
        },
        "catalog_version": read.version,
        "catalog_as_of": read.today,
        "cache": {"freshness": read.freshness, "fetched_at": read.snapshot.fetched_at},
        "limited": bool(catalog.limited_sources),
        "limited_sources": catalog.limited_sources,
    })


@never_cache
@require_POST
def add_upcoming_igdb_game(request, igdb_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to add games to your library."}, status=401)
    if not 0 < igdb_id <= MAX_IGDB_ID:
        return JsonResponse({"error": "Invalid game identifier."}, status=400)

    token = request.POST.get("token", "")
    try:
        target = signing.loads(token, salt=ADD_TOKEN_SALT, max_age=ADD_TOKEN_MAX_AGE) if len(token) <= 512 else None
    except signing.SignatureExpired:
        return JsonResponse({"code": "token_expired", "error": "This action expired."}, status=403)
    except signing.BadSignature:
        target = None
    if target != [request.user.pk, igdb_id]:
        return JsonResponse({"error": "This action is unavailable for your account."}, status=403)

    try:
        entry, created = add_igdb_game_to_library(request.user, igdb_id)
    except CatalogConflict:
        return JsonResponse({"error": "The catalog identity needs review."}, status=409)
    except OperationalError as error:
        return database_busy_response(error, payload={"error": LIBRARY_BUSY})
    except (RequestException, ValueError, TypeError, KeyError):
        return JsonResponse({"error": "Unable to add the game right now. Please try again."}, status=503)
    if entry is None:
        return JsonResponse({"error": "This game could not be found on IGDB."}, status=404)
    return JsonResponse({
        "success": True, "created": created, "game_id": entry.game_id, "library_status": entry.status,
        "details_url": reverse("game_detail", args=[entry.game_id]),
    })
