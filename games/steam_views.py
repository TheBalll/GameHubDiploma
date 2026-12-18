import re
import secrets
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError
from django.db.models import Count, F, Sum
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .models import SteamAccount, SteamOwnedGame
from .services.catalog_identity import write_catalog
from .services.steam_library_enrichment import enrich_synced_library
from .services.game_communities import external_group_url
from .services.steam_products import (
    load_steam_products, non_game_product_type, product_type_label, steam_catalog_link_matches,
)
from .services.steam_sync import SYNC_MESSAGES, sync_status, sync_steam_library


OPENID_NAMESPACE = "http://specs.openid.net/auth/2.0"
OPENID_IDENTIFIER = (
    "http://specs.openid.net/auth/2.0/identifier_select"
)

STEAM_ID_PATTERN = re.compile(
    r"^https?://steamcommunity\.com/openid/id/(\d{17})$"
)

SESSION_KEY = "steam_openid_pending"
MAX_AUTH_AGE_SECONDS = 900



@login_required(login_url="login")
@require_GET
@never_cache
def steam_settings_page(request):
    # Get the connected Steam account
    steam_account = SteamAccount.objects.filter(
        user=request.user
    ).first()

    steam_games = []
    steam_games_count = 0

    if steam_account:
        # Count imported Steam games
        steam_games_count = steam_account.owned_games.count()

        # Show the games with the most playtime
        owned_games = (
            steam_account.owned_games
            .order_by(F("playtime_minutes").desc(nulls_last=True), "name", "steam_app_id")[:8]
        )

        steam_games = [
            {
                "name": game.name,
                "hours": game.playtime_hours,
            }
            for game in owned_games
        ]

    context = {
        "steam_account": steam_account,
        "steam_games": steam_games,
        "steam_sync": sync_status(steam_account, games_count=steam_games_count),
    }
    template = "games/_steam_settings_games.html" if request.GET.get("fragment") == "1" else "games/steam_settings.html"
    return render(request, template, context)



@login_required(login_url="login")
@require_POST
def steam_connect(request):
    # Prevent replacing an existing connection
    if SteamAccount.objects.filter(user=request.user).exists():
        messages.info(
            request,
            "A Steam account is already connected."
        )
        return redirect("steam_settings")

    # Generate a unique state for this authentication attempt
    state = secrets.token_urlsafe(32)

    callback_url = request.build_absolute_uri(
        reverse("steam_callback")
    )

    return_to = callback_url + "?" + urlencode({
        "state": state
    })

    realm = request.build_absolute_uri("/")

    # Save the expected callback details in the user's session
    request.session[SESSION_KEY] = {
        "state": state,
        "user_id": request.user.pk,
        "return_to": return_to,
        "created_at": timezone.now().timestamp(),
        "auto_sync_enabled": request.POST.get("auto_sync_enabled") == "true",
    }

    parameters = {
        "openid.ns": OPENID_NAMESPACE,
        "openid.mode": "checkid_setup",
        "openid.return_to": return_to,
        "openid.realm": realm,
        "openid.claimed_id": OPENID_IDENTIFIER,
        "openid.identity": OPENID_IDENTIFIER,
    }

    steam_url = (
        settings.STEAM_OPENID_ENDPOINT
        + "?"
        + urlencode(parameters)
    )

    return redirect(steam_url)


def verify_steam_response(parameters):
    # Ask Steam to verify the signed authentication response
    verification_data = {
        key: value
        for key, value in parameters.items()
        if key.startswith("openid.")
    }

    verification_data["openid.mode"] = "check_authentication"

    encoded_data = urlencode(
        verification_data
    ).encode("utf-8")

    verification_request = Request(
        settings.STEAM_OPENID_ENDPOINT,
        data=encoded_data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded"
        },
        method="POST"
    )

    try:
        with urlopen(
            verification_request,
            timeout=10
        ) as response:
            result = response.read(4096).decode("utf-8")

    except (URLError, TimeoutError, UnicodeError, ValueError):
        return False

    response_fields = {}

    for line in result.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            response_fields[key.strip()] = value.strip()

    return response_fields.get("is_valid") == "true"


@login_required(login_url="login")
@require_GET
def steam_callback(request):
    # Consume the pending attempt to prevent repeated callbacks
    pending = request.session.pop(SESSION_KEY, None)

    if not isinstance(pending, dict):
        messages.error(
            request,
            "Steam connection expired. Please try again."
        )
        return redirect("steam_settings")

    # Verify that the callback belongs to this user and session
    state = request.GET.get("state", "")
    expected_state = pending.get("state", "")

    if (
        not isinstance(state, str)
        or not isinstance(expected_state, str)
        or not expected_state
        or not secrets.compare_digest(state, expected_state)
        or pending.get("user_id") != request.user.pk
    ):
        messages.error(
            request,
            "Invalid Steam authentication state."
        )
        return redirect("steam_settings")

    # Reject expired authentication attempts
    created_at = pending.get("created_at", 0)

    if (
        not isinstance(created_at, (int, float))
        or not 0 <= timezone.now().timestamp() - created_at
        <= MAX_AUTH_AGE_SECONDS
    ):
        messages.error(
            request,
            "Steam connection expired. Please try again."
        )
        return redirect("steam_settings")

    if request.GET.get("openid.mode") == "cancel":
        messages.info(request, "Steam connection cancelled.")
        return redirect("steam_settings")

    required_fields = [
        "openid.ns",
        "openid.mode",
        "openid.op_endpoint",
        "openid.claimed_id",
        "openid.identity",
        "openid.return_to",
        "openid.response_nonce",
        "openid.signed",
        "openid.sig",
    ]

    # Reject missing or duplicated authentication parameters
    if any(
        len(request.GET.getlist(field)) != 1
        for field in required_fields
    ):
        messages.error(request, "Invalid Steam response.")
        return redirect("steam_settings")

    # Validate the OpenID provider and callback destination
    if (
        request.GET["openid.ns"] != OPENID_NAMESPACE
        or request.GET["openid.mode"] != "id_res"
        or request.GET["openid.op_endpoint"]
        != settings.STEAM_OPENID_ENDPOINT
        or request.GET["openid.return_to"]
        != pending.get("return_to")
    ):
        messages.error(request, "Invalid Steam response.")
        return redirect("steam_settings")

    # Ensure important identity fields were signed by Steam
    signed_fields = set(
        request.GET["openid.signed"].split(",")
    )

    expected_signed_fields = {
        "op_endpoint",
        "claimed_id",
        "identity",
        "return_to",
        "response_nonce",
    }

    if not expected_signed_fields.issubset(signed_fields):
        messages.error(request, "Invalid Steam signature.")
        return redirect("steam_settings")

    claimed_id = request.GET["openid.claimed_id"]
    identity = request.GET["openid.identity"]

    # Both identities must refer to the same Steam account
    if claimed_id != identity:
        messages.error(request, "Steam identity mismatch.")
        return redirect("steam_settings")

    match = STEAM_ID_PATTERN.fullmatch(claimed_id)

    if not match:
        messages.error(request, "Invalid Steam ID.")
        return redirect("steam_settings")

    # Never trust the callback without server-side verification
    if not verify_steam_response(request.GET):
        messages.error(
            request,
            "Steam could not verify your account."
        )
        return redirect("steam_settings")

    steam_id = match.group(1)

    # Prevent linking one Steam account to multiple GameHub users
    if SteamAccount.objects.filter(
        steam_id=steam_id
    ).exclude(user=request.user).exists():
        messages.error(
            request,
            "This Steam account is already linked to another user."
        )
        return redirect("steam_settings")

    if SteamAccount.objects.filter(user=request.user).exists():
        messages.error(
            request,
            "You already have a connected Steam account."
        )
        return redirect("steam_settings")

    # Save the verified Steam identity
    try:
        account = SteamAccount.objects.create(
            user=request.user,
            steam_id=steam_id,
            auto_sync_enabled=pending.get("auto_sync_enabled") is True,
        )
    except (IntegrityError, OperationalError):
        messages.error(
            request,
            "Steam account could not be linked."
        )
        return redirect("steam_settings")

    messages.success(
        request,
        "Steam account connected successfully."
    )
    try:
        outcome = sync_steam_library(request.user.pk, mode="initial", initial_account_id=account.pk)
    except OperationalError:
        outcome = "busy"
    if outcome in ("cooldown", "busy"):
        request.session["steam_initial_sync_pending"] = account.pk
    elif outcome == SteamAccount.SyncResult.SUCCESS:
        request.session["steam_enrichment_pending"] = account.pk
    _sync_message(request, outcome)

    return redirect("steam_settings")


def _current_account(request):
    return SteamAccount.objects.filter(user=request.user).first()


def _json_sync_result(request, outcome, *, status=200):
    return JsonResponse({"outcome": outcome, "message": SYNC_MESSAGES[outcome],
                         "steam": sync_status(_current_account(request))}, status=status)


def _wants_json(request):
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


@login_required(login_url="login")
@require_POST
@never_cache
def steam_sync_library(request):
    mode = request.POST.get("mode", "manual")
    if mode not in ("manual", "auto", "initial"):
        return JsonResponse({"message": "Invalid sync mode."}, status=400)
    initial_id = request.session.get("steam_initial_sync_pending") if mode == "initial" else None
    if mode == "initial" and initial_id is None:
        return _json_sync_result(request, "superseded", status=409)
    try:
        outcome = sync_steam_library(request.user.pk, mode=mode, initial_account_id=initial_id)
    except OperationalError:
        outcome = "busy"
    if mode == "initial" and outcome not in ("cooldown", "syncing", "busy"):
        request.session.pop("steam_initial_sync_pending", None)
    if outcome == SteamAccount.SyncResult.SUCCESS:
        request.session.pop("steam_initial_sync_pending", None)
        account_id = SteamAccount.objects.filter(
            user=request.user,
        ).values_list("pk", flat=True).first()
        if account_id is not None:
            request.session["steam_enrichment_pending"] = account_id
    if mode == "auto" or request.session.get("steam_login_sync_pending"):
        request.session.pop("steam_login_sync_pending", None)
    if mode != "manual" or _wants_json(request):
        if outcome == "busy":
            return JsonResponse({"outcome": outcome, "message": SYNC_MESSAGES[outcome]}, status=503)
        return _json_sync_result(request, outcome)
    _sync_message(request, outcome)
    return redirect("steam_settings")


def _sync_message(request, outcome):
    if outcome == SteamAccount.SyncResult.SUCCESS:
        messages.success(request, SYNC_MESSAGES[outcome])
    elif outcome in ("fresh", "disabled", "syncing", "cooldown"):
        messages.info(request, SYNC_MESSAGES[outcome])
    else:
        messages.error(request, SYNC_MESSAGES[outcome])


@login_required(login_url="login")
@require_GET
@never_cache
def steam_sync_status(request):
    return JsonResponse(sync_status(_current_account(request)))


@login_required(login_url="login")
@require_POST
@never_cache
def steam_enrich_library(request):
    account_id = request.session.get("steam_enrichment_pending")
    if account_id is None:
        return JsonResponse({"outcome": "skipped", "changed": False})
    try:
        outcome, changed = enrich_synced_library(request.user.pk, account_id)
    except OperationalError:
        return JsonResponse({"outcome": "busy", "changed": False}, status=503)
    if outcome not in ("cooldown", "enriching"):
        request.session.pop("steam_enrichment_pending", None)
    return JsonResponse({"outcome": outcome, "changed": changed})


def _connection_id(request):
    value = request.POST.get("connection_id", "")
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,18}", value) and int(value) <= 2**63 - 1 else None


@login_required(login_url="login")
@require_POST
@never_cache
def steam_sync_settings(request):
    account_id = _connection_id(request)
    enabled = request.POST.get("enabled")
    if account_id is None or enabled not in ("true", "false"):
        return JsonResponse({"message": "Invalid Steam sync setting."}, status=400)
    accounts = SteamAccount.objects.filter(user=request.user, pk=account_id)
    try:
        updated = write_catalog(lambda: accounts.update(auto_sync_enabled=enabled == "true"))
    except OperationalError:
        return JsonResponse({"message": SYNC_MESSAGES["busy"]}, status=503)
    if not updated:
        return _json_sync_result(request, "disconnected", status=409)
    if _wants_json(request):
        return JsonResponse(sync_status(_current_account(request)))
    return redirect("steam_settings")


@login_required(login_url="login")
@require_POST
@never_cache
def steam_disconnect(request):
    account_id = _connection_id(request)
    accounts = SteamAccount.objects.filter(user=request.user, pk=account_id)
    try:
        deleted, _ = write_catalog(accounts.delete)
    except OperationalError:
        messages.error(request, "GameHub could not disconnect Steam right now. Please try again.")
    else:
        if deleted:
            request.session.pop(SESSION_KEY, None)
            request.session.pop("steam_initial_sync_pending", None)
            request.session.pop("steam_enrichment_pending", None)
            messages.success(request, "Steam account disconnected.")
        else:
            messages.info(request, "This Steam connection is no longer active.")
    return redirect("steam_settings")


@login_required(login_url="login")
@require_GET
@never_cache
def steam_library_page(request):
    # Get the connected Steam account
    steam_account = SteamAccount.objects.filter(
        user=request.user
    ).first()

    if not steam_account:
        if request.GET.get("fragment") == "1":
            return JsonResponse({"message": SYNC_MESSAGES["disconnected"]}, status=409)
        messages.info(
            request,
            "Connect your Steam account first."
        )
        return redirect("steam_settings")

    # Get all imported Steam games
    all_games = SteamOwnedGame.objects.filter(
        steam_account=steam_account
    ).select_related("game")

    # Calculate statistics from the complete library
    stats = all_games.aggregate(games=Count("pk"), minutes=Sum("playtime_minutes"))
    total_games, total_minutes = stats["games"], stats["minutes"]
    total_hours = None
    if total_minutes is not None or total_games == 0:
        total_hours = round((total_minutes or 0) / 60, 1)

    # Read search and sorting preferences
    search_query = request.GET.get("q", "").strip()[:100]
    sort = request.GET.get("sort", "most_played")

    sort_options = {
        "most_played": (F("playtime_minutes").desc(nulls_last=True), "name", "steam_app_id"),
        "least_played": (F("playtime_minutes").asc(nulls_last=True), "name", "steam_app_id"),
        "name": ("name", "steam_app_id"),
    }

    if sort not in sort_options:
        sort = "most_played"

    # Filter games by name
    games = all_games

    if search_query:
        games = games.filter(
            name__icontains=search_query
        )

    # Apply the selected sorting order
    games = games.order_by(*sort_options[sort])

    # Show 24 games per page
    paginator = Paginator(games, 24)
    page_obj = paginator.get_page(
        request.GET.get("page")
    )

    # Prepare playtime in hours for the template
    page_entries = list(page_obj.object_list)
    products = load_steam_products(entry.steam_app_id for entry in page_entries)
    page_games = [
        {
            "entry": entry,
            "hours": entry.playtime_hours,
            "community_url": None if non_game_product_type(products.get(entry.steam_app_id)) else
                external_group_url(request, entry.steam_app_id, entry.name, steam=True),
            "product_type_label": product_type_label(products.get(entry.steam_app_id)),
            "catalog_link": steam_catalog_link_matches(
                entry.game, entry.steam_app_id, exact_required=non_game_product_type(products.get(entry.steam_app_id)),
            ),
        }
        for entry in page_entries
    ]

    context = {
        "steam_account": steam_account,
        "total_games": total_games,
        "total_hours": total_hours,
        "results_count": paginator.count,
        "search_query": search_query,
        "sort": sort,
        "page_obj": page_obj,
        "page_games": page_games,
    }
    if request.GET.get("fragment") == "1":
        return render(request, "games/_steam_library_results.html", context)
    context["steam_sync"] = sync_status(steam_account, games_count=total_games)
    return render(request, "games/steam_library.html", context)
