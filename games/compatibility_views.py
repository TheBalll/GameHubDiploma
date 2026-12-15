from django.contrib import messages
from django.contrib.auth.models import User
from django.core.paginator import InvalidPage
from django.db import OperationalError
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.vary import vary_on_headers

from config.error_views import forbidden, not_found
from .http_errors import database_busy_response
from .services.compatibility_access import (
    ComparisonUnavailable, accepted_friendship, change_sharing, demo_pair, demo_viewer, sharing_state, update_sharing_mode,
)
from .services.compatibility_details import common_game_page, comparison_details
from .services.compatibility_profile import build_compatibility_profiles


def _shared_friendship(request, friend_id):
    friendship = accepted_friendship(request.user.pk, friend_id)
    if friendship and sharing_state(friendship, request.user.pk)["allowed"]:
        return friendship.pk
    return None


@never_cache
@require_GET
def compatibility_details(request, friend_id):
    if not demo_pair(request, friend_id):
        return not_found(request, None)
    friendship = _shared_friendship(request, friend_id)
    if friendship is None:
        return forbidden(request, None)
    if "common_page" in request.GET:
        number = request.GET.get("common_page", "")
        if not number.isascii() or not number.isdecimal() or len(number) > 8:
            return not_found(request, None)
        first, second = build_compatibility_profiles(request.user.pk, friend_id, with_metadata=False)
        try:
            page = common_game_page(first, second, friend_id=friend_id, page_number=int(number))
        except InvalidPage:
            return not_found(request, None)
        if _shared_friendship(request, friend_id) != friendship:
            return forbidden(request, None)
        return render(request, "games/_common_page.html", {
            **page, "previous": int(number) - 1, "next": int(number) + 1, "friend_id": friend_id,
        })
    people = User.objects.select_related("profile").in_bulk((request.user.pk, friend_id))
    if len(people) != 2:
        return not_found(request, None)
    response = render(request, "games/compatibility.html", {
        "players": (people[request.user.pk], people[friend_id]),
        "friend_id": friend_id,
    })
    response["Referrer-Policy"] = "same-origin"
    return response


@never_cache
@vary_on_headers("X-GameHub-Account")
@require_GET
def compatibility_data(request, friend_id):
    account = request.headers.get("X-GameHub-Account")
    if not demo_pair(request, friend_id) or (account is not None and account != str(request.user.pk)):
        return JsonResponse({"error": "This comparison is unavailable."}, status=404)
    try:
        friendship_id = _shared_friendship(request, friend_id)
        if friendship_id is None:
            return JsonResponse({"error": "This comparison is unavailable."}, status=403)
        raw_page = request.GET.get("page")
        if set(request.GET) - {"page"} or (
            raw_page is not None and (
                len(request.GET.getlist("page")) != 1
                or not raw_page.isascii() or not raw_page.isdecimal() or len(raw_page) > 8 or int(raw_page) < 1
            )
        ):
            return JsonResponse({"error": "Choose a valid common games page."}, status=400)
        first, second = build_compatibility_profiles(request.user.pk, friend_id, with_metadata=raw_page is None)
        if raw_page is None:
            data = comparison_details(first, second, friend_id=friend_id)
        else:
            data = common_game_page(first, second, friend_id=friend_id, page_number=int(raw_page))
        if _shared_friendship(request, friend_id) != friendship_id:
            return JsonResponse({"error": "This comparison is unavailable."}, status=403)
        return JsonResponse(data)
    except InvalidPage:
        return JsonResponse({"error": "The common games list changed. Reload the comparison."}, status=400)
    except OperationalError as error:
        return database_busy_response(error, payload={"error": "Comparison is busy. Please try again."})


@never_cache
@require_POST
def compatibility_change(request, friend_id):
    if not demo_pair(request, friend_id):
        return not_found(request, None)

    wants_json = request.get_preferred_type(("text/html", "application/json")) == "application/json"
    try:
        action = request.POST.get("action")
        change_sharing(request.user.pk, friend_id, action, request.POST.get("category", ""))
    except ComparisonUnavailable:
        return forbidden(request, None)
    except ValueError:
        return JsonResponse({"error": "Choose a valid sharing action."}, status=400)
    except OperationalError as error:
        message = "Sharing settings are busy. Please try again."
        return database_busy_response(error, message=message, payload={"error": message} if wants_json else None)
    if wants_json:
        return JsonResponse({"success": True})
    if action == "report":
        messages.success(request, "Your report was received.", extra_tags="compatibility-report")
    return redirect("public_profile", user_id=friend_id)


@never_cache
@require_POST
def compatibility_settings(request):
    account = request.headers.get("X-GameHub-Account")
    if not demo_viewer(request) or (account is not None and account != str(request.user.pk)):
        return not_found(request, None)

    wants_json = request.get_preferred_type(("text/html", "application/json")) == "application/json"
    mode = request.POST.get("mode")
    try:
        if set(request.POST) - {"mode", "csrfmiddlewaretoken"} or len(request.POST.getlist("mode")) != 1:
            raise ValueError("Invalid sharing settings.")
        update_sharing_mode(request.user.pk, mode)
    except ValueError:
        message = "Choose a valid sharing mode."
        if wants_json:
            return JsonResponse({"error": message}, status=400)
        messages.error(request, message, extra_tags="compatibility-settings")
    except OperationalError as error:
        message = "Sharing settings are busy. Please try again."
        return database_busy_response(error, message=message, payload={"error": message} if wants_json else None)
    else:
        if wants_json:
            return JsonResponse({"mode": mode})
        messages.success(request, "Sharing settings saved.", extra_tags="compatibility-settings")
    return redirect("profile")
