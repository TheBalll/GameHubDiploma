"""Runtime boundaries for the temporary, loopback-only GameHub presentation."""

from contextlib import contextmanager

from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.http import HttpResponse, HttpResponseForbidden, HttpResponseNotFound, JsonResponse
from django.shortcuts import redirect
from django.test import override_settings
from django.utils.cache import add_never_cache_headers

from games.community_forms import validate_demo_text

from .community_access import approved_account, demo_runtime, verified_demo_database
from .community_demo import provision_demo
from .complete_demo_data import seed_complete_data
from .game_communities import seed_game_communities
from .complete_demo_providers import offline_providers
from .teammate_demo_data import seed_team_discovery


class DemoBackend(ModelBackend):
    def user_can_authenticate(self, user):
        demo = getattr(settings, "COMMUNITY_DEMO", None)
        return bool(settings.DEBUG and demo and demo.complete and verified_demo_database(demo)
                    and approved_account(user, demo) and super().user_can_authenticate(user))


class DemoBoundary:
    """Installed only while the complete demo owns the active database."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        demo = demo_runtime(request)
        if not demo or not demo.complete or request.path_info.startswith(settings.MEDIA_URL):
            return HttpResponseNotFound()
        if request.path_info == "/favicon.ico" and request.method in {"GET", "HEAD"}:
            return HttpResponse(status=204)
        response = self.get_response(request)
        if response.status_code == 404 and response.get("Content-Type", "").startswith("text/html"):
            response = HttpResponseNotFound("This page is unavailable in the local demo.")
        if response.status_code >= 500 and response.get("Content-Type", "").startswith("text/html"):
            response = HttpResponse("Demo unavailable. Try again or restart the local demo.", status=503)
        add_never_cache_headers(response)
        response["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; connect-src 'self'; form-action 'self'; "
            "base-uri 'self'; object-src 'none'; frame-ancestors 'none'"
        )
        return response

    def process_view(self, request, view, args, kwargs):
        route = request.resolver_match.view_name
        if route in {"login", "register", "admin:login"}:
            return None
        if not approved_account(request.user, settings.COMMUNITY_DEMO):
            if route == "home" and request.method == "GET":
                return redirect("login")
            return HttpResponseNotFound()
        if route != "community_demo_asset" and route != "logout":
            # The roster is small and fixed. Fail closed if any account was substituted or added.
            accounts = settings.COMMUNITY_DEMO.accounts
            actual = dict(User.objects.values_list("pk", "username"))
            if len(actual) != len(accounts) or any(actual.get(pk) != a.username for pk, a in accounts.items()):
                return HttpResponseNotFound()
        if route in {"steam_connect", "steam_callback", "import_steam_game", "import_igdb_game",
                     "recommended_igdb_details", "add_recommended_igdb_game", "add_upcoming_igdb_game"}:
            return HttpResponseNotFound()
        if route == "edit_profile" and request.method == "POST":
            if request.POST.get("username") != request.user.username or request.FILES:
                return HttpResponseForbidden("Keep the demo username and artwork.")
        if request.method == "POST" and route in {"edit_profile", "game_detail", "edit_review"}:
            for name in ("profile_name", "bio", "comment"):
                try:
                    validate_demo_text(request.POST.get(name, ""))
                except ValidationError as error:
                    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                        return JsonResponse({"errors": {name: [{"message": error.messages[0]}]}}, status=400)
                    return HttpResponse(error.messages[0], status=400, content_type="text/plain")
        return None


@contextmanager
def complete_demo(port, password, staff_password, admin_password, *, progress=None):
    with override_settings(
        MIDDLEWARE=["games.services.complete_demo.DemoBoundary", *settings.MIDDLEWARE],
        AUTHENTICATION_BACKENDS=["games.services.complete_demo.DemoBackend"],
        IGDB_CLIENT_ID="", IGDB_CLIENT_SECRET="", STEAM_API_KEY="", STEAM_OPENID_ENDPOINT="",
    ), provision_demo(port, password, progress=progress, teammates=True, complete=True) as demo:
        if getattr(settings, "PRESENTATION_CHILD", False):
            with override_settings(COMPATIBILITY_DEMO_USER_IDS=frozenset(demo.accounts)):
                yield demo
            return
        seed_team_discovery(demo)
        if progress:
            progress("Preparing personal profiles, friends and simulated libraries...")
        responses = seed_complete_data(demo, staff_password, admin_password)
        with override_settings(COMPATIBILITY_DEMO_USER_IDS=frozenset(demo.accounts)), offline_providers(demo, port, responses):
            seed_game_communities(demo)
            yield demo
