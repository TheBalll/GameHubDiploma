from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from .forms import AccountEmailForm
import re
from hashlib import sha256

import requests
from django.shortcuts import render, get_object_or_404, redirect
from django.http import JsonResponse, HttpResponseForbidden, HttpResponseRedirect, Http404
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.cache import add_never_cache_headers
from django.db.models import Q, Avg, Count
from django.core.exceptions import PermissionDenied

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.decorators import login_required

from django.views.decorators.http import require_GET, require_POST

from .models import CompatibilityReport, Game, Review, LibraryEntry, UserProfile, SteamAccount, SteamOwnedGame
from .forms import ReviewForm, LibraryEntryForm, UserProfileForm, UserEditForm
from .http_errors import LIBRARY_BUSY, database_busy_response
from django.core.paginator import Paginator
from games.services.igdb import search_games as search_igdb_games
from django.views.decorators.http import require_POST
from games.services.game_import import igdb_game_defaults, import_game_from_igdb
from django.utils import timezone
from games.models import Game
from games.services.steam import search_steam_games
from games.services.game_import import import_game_from_steam
from games.services.game_details import game_overview, similar_catalog_games
from games.services.library_entries import add_catalog_game
from games.services.library_matching import library_matches
from games.services.profile_activity import recent_activity
from games.services.profile_statistics import profile_statistics
from games.services.game_communities import external_group_url, game_community_url
from games.services.community_access import demo_runtime, demo_viewer as community_demo_viewer, visible_game_cover
from games.services.community_discussions import related_discussions
from games.services.teammate_access import teammates_demo
from games.services.compatibility_access import (
    accepted_friendship, demo_pair, demo_viewer, invalidate_changed_friendship, sharing_state, write_friendship,
)
from games.services.steam_sync import sync_status
from games.services.retry_after import provider_retry_seconds
from games.services.catalog_identity import CatalogConflict, confirmed_steam_igdb_links, write_catalog
from games.services.steam_products import (
    load_steam_products, non_game_product_type, product_type_label, steam_catalog_link_matches,
)
from django.core.cache import cache
from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404, redirect
from django.contrib import messages
from .models import FriendRequest
from django.db import OperationalError, transaction
from django.views.decorators.cache import never_cache
from django.views.decorators.vary import vary_on_headers
from random import randrange
from .services.social_home import social_home
from .services.community_access import local_game_access
from .services.rating_comparison import comparison, comparison_grants, set_permission


def _catalog_highlights(*, explore=False):
    # Select a random featured game with an image
    featured_games = (
        Game.objects
        .exclude(background_image="")
        .order_by("id")
    )

    # Find the highest-rated games
    community_picks = (
        Game.objects
        .annotate(
            avg_rating=Avg("review__rating"),
            review_count=Count("review")
        )
        .filter(review_count__gt=0)
        .order_by("-avg_rating", "-review_count", "title")[:4]
    )

    if explore:
        community_picks = list(community_picks)
        alternatives = featured_games.exclude(pk__in=[game.pk for game in community_picks])
        if alternatives.exists():
            featured_games = alternatives

    featured_count = featured_games.count()

    featured_game = (
        featured_games[randrange(featured_count)]
        if featured_count > 0
        else None
    )

    return {"featured_game": featured_game, "community_picks": community_picks}


@never_cache
def home(request):
    social = social_home(request)
    if social:
        return render(request, "games/home.html", {"social": social})

    # Load games with their community ratings
    discover_games = (
        Game.objects
        .exclude(background_image="")
        .annotate(
            avg_rating=Avg("review__rating"),
            review_count=Count("review")
        )
        .order_by("-id")[:6]
    )

    context = {**_catalog_highlights(), "discover_games": discover_games}
    return render(request, "games/home.html", context)

def games_list(request):
    if request.GET.get("load_more") != "1":
        return search_results(request)

    # Keep the original fragment contract for older links and clients.
    page_obj = Paginator(Game.objects.order_by("id"), 20).get_page(request.GET.get("page", 1))
    response = render(request, "games/_game_cards.html", {"games": page_obj})
    if page_obj.has_next():
        response["X-GameHub-Catalog-Next"] = str(page_obj.next_page_number())
    return response


REVIEW_ALREADY_EXISTS = "You already have a review for this game. Use Edit Review to update it."


def _review_write_unavailable(error, is_ajax):
    message = "Reviews are busy right now. Please try again."
    return database_busy_response(error, message=message, payload={"success": False, "message": message} if is_ajax else None)


def _library_write_unavailable(error, is_ajax):
    return database_busy_response(error, payload={"success": False, "error": LIBRARY_BUSY} if is_ajax else None)


def _review_not_found(is_ajax):
    message = "This review is no longer available."
    if is_ajax:
        return JsonResponse({"success": False, "message": message}, status=404)
    raise Http404(message)


@vary_on_headers("Accept")
def game_detail(request, game_id):
    if request.method == "GET" and request.get_preferred_type(("text/html", "application/json")) == "application/json":
        if request.user.is_authenticated:
            status = LibraryEntry.objects.filter(user=request.user, game_id=game_id).values_list("status", flat=True).first()
            response = JsonResponse({
                "saved": status is not None,
                "details_url": request.path if status is not None else None,
            })
            if status is not None:
                response["X-GameHub-Library-Status"] = status
        else:
            response = JsonResponse({"error": "Sign in to check My Library."}, status=401)
        add_never_cache_headers(response)
        return response

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    if request.method == "POST" and not request.user.is_authenticated:
        if is_ajax:
            return JsonResponse({"success": False, "message": "You must be logged in."}, status=403)
        return redirect("login")

    game = None
    if request.method == "POST":
        form = ReviewForm(request.POST)
        if form.is_valid():
            def save():
                reviewed_game = get_object_or_404(Game, pk=game_id)
                # get_or_create uses the unique constraint to resolve competing inserts.
                review, created = Review.objects.get_or_create(
                    user=request.user, game=reviewed_game, defaults=form.cleaned_data,
                )
                return reviewed_game, review, created

            try:
                game, review, created = write_catalog(save)
            except OperationalError as error:
                return _review_write_unavailable(error, is_ajax)

            if not created:
                if is_ajax:
                    return JsonResponse({
                        "success": False,
                        "message": REVIEW_ALREADY_EXISTS,
                        "edit_url": reverse("edit_review", args=[review.pk]),
                    }, status=409)
            elif is_ajax:
                profile = getattr(
                    request.user,
                    "profile",
                    None
                )

                display_name = request.user.username
                avatar_url = ""

                if profile:
                    display_name = (
                        profile.profile_name
                        or request.user.username
                    )

                    if profile.avatar:
                        avatar_url = profile.avatar.url

                return JsonResponse({
                    "success": True,
                    "review": {
                        "id": review.id,
                        "rating": review.rating,
                        "comment": review.comment,
                        "date": review.created_at.strftime("%d %b %Y"),
                        "author": display_name,
                        "avatar_url": avatar_url,
                        "profile_url": reverse(
                            "public_profile",
                            kwargs={
                                "user_id": request.user.id
                            }
                        ),
                        "edit_url": reverse(
                            "edit_review",
                            kwargs={
                                "review_id": review.id
                            }
                        ),
                        "delete_url": reverse(
                            "delete_review",
                            kwargs={
                                "review_id": review.id
                            }
                        )
                    }
                }, status=201)

            else:
                return redirect(reverse("game_detail", args=[game.pk]) + "#reviews")
        elif is_ajax:
            return JsonResponse({
                "success": False,
                "errors": form.errors.get_json_data()
            }, status=400)
    else:
        form = ReviewForm()

    if game is None:
        game = get_object_or_404(Game, pk=game_id)
    reviews = list(Review.objects.filter(game=game).select_related("user", "user__profile"))
    own_review = next((review for review in reviews if review.user_id == request.user.pk), None)
    library_entry = LibraryEntry.objects.filter(user=request.user, game=game).first() if request.user.is_authenticated else None
    steam_store_url = None
    if game.steam_id and game.igdb_id and demo_runtime(request) is None:
        if confirmed_steam_igdb_links([game.steam_id]).get(game.steam_id) == game.igdb_id:
            steam_store_url = f"https://store.steampowered.com/app/{game.steam_id}/"
    review_conflict = request.method == "POST" and own_review is not None
    overview = game_overview(game)
    response = render(request, "games/game_detail.html", {
        **overview,
        "similar": similar_catalog_games(game, overview["facts"]),
        "reviews": reviews,
        "form": form,
        "own_review": own_review,
        "review_conflict": review_conflict,
        "game_community_url": game_community_url(request, game),
        "related_discussions": related_discussions(game) if community_demo_viewer(request) else (),
        "is_in_library": library_entry is not None,
        "library_entry": library_entry,
        "library_status_choices": LibraryEntry.STATUS_CHOICES,
        "steam_store_url": steam_store_url,
        "rating_count": len(reviews),
        "rating_average": sum(review.rating for review in reviews) / len(reviews) if reviews else None,
    }, status=409 if review_conflict else 200)
    if teammates_demo(request):
        add_never_cache_headers(response)
    return response

def register(request):
    demo = demo_runtime(request)
    if demo and demo.teammates_enabled:
        return redirect("login")
    if request.user.is_authenticated:
        return redirect("home")

    if request.method == "POST":
        form = UserCreationForm(request.POST)

        is_ajax = (
            request.headers.get("X-Requested-With")
            == "XMLHttpRequest"
        )

        if form.is_valid():
            form.save()

            if is_ajax:
                return JsonResponse({
                    "success": True,
                    "message": "Account created successfully!",
                    "redirect_url": reverse("login")
                }, status=201)

            return redirect("login")

        if is_ajax:
            return JsonResponse({
                "success": False,
                "message": "Please correct the errors below.",
                "errors": form.errors.get_json_data()
            }, status=400)

    else:
        form = UserCreationForm()

    return render(request, "games/register.html", {
        "form": form
    })

def login_view(request):
    if request.user.is_authenticated:
        return redirect("home")

    next_url = request.POST.get("next", request.GET.get("next", "")).strip()
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        next_url = ""
    context = {"next_url": next_url}

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        is_ajax = (
            request.headers.get("X-Requested-With")
            == "XMLHttpRequest"
        )

        if not username or not password:
            message = "Please enter your username and password."

            if is_ajax:
                return JsonResponse({
                    "success": False,
                    "message": message
                }, status=400)

            return render(request, "games/login.html", {
                **context,
                "error": message
            })

        user = authenticate(
            request,
            username=username,
            password=password
        )

        if user is not None:
            login(request, user)
            request.session["steam_login_sync_pending"] = True
            redirect_url = next_url or reverse("home")

            if is_ajax:
                return JsonResponse({
                    "success": True,
                    "redirect_url": redirect_url
                })

            return HttpResponseRedirect(redirect_url)

        message = "Invalid username or password."

        if is_ajax:
            return JsonResponse({
                "success": False,
                "message": message
            }, status=400)

        return render(request, "games/login.html", {
            **context,
            "error": message
        })

    return render(request, "games/login.html", context)


@require_POST
def logout_view(request):
    logout(request)
    return redirect('home')

@login_required
@require_POST
def delete_review(request, review_id):
    review = get_object_or_404(Review, id=review_id)

    if review.user_id != request.user.pk and not request.user.is_staff:
        return HttpResponseForbidden("You cannot delete this review.")

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    deletable = Review.objects.filter(pk=review.pk, game_id=review.game_id)
    if not request.user.is_staff:
        deletable = deletable.filter(user=request.user)
    try:
        deleted, _ = write_catalog(deletable.delete)
    except OperationalError as error:
        return _review_write_unavailable(error, is_ajax)
    if not deleted:
        return _review_not_found(is_ajax)

    if is_ajax:
        return JsonResponse({"success": True})

    return redirect(reverse("game_detail", args=[review.game_id]) + "#reviews")

@login_required
def edit_review(request, review_id):
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    review = Review.objects.filter(pk=review_id, user=request.user).first()
    if review is None:
        return _review_not_found(is_ajax)

    if request.method == "POST":
        form = ReviewForm(request.POST, instance=review)

        if form.is_valid():
            editable = Review.objects.filter(pk=review.pk, user=request.user, game_id=review.game_id)
            try:
                updated = write_catalog(lambda: editable.update(**form.cleaned_data))
            except OperationalError as error:
                return _review_write_unavailable(error, is_ajax)
            if not updated:
                return _review_not_found(is_ajax)

            if is_ajax:
                return JsonResponse({
                    "success": True,
                    "review": {
                        "id": review.pk,
                        "rating": review.rating,
                        "comment": review.comment,
                    }
                })

            return redirect(
                reverse(
                    "game_detail",
                    kwargs={"game_id": review.game_id}
                ) + "#reviews"
            )

        if is_ajax:
            return JsonResponse({
                "success": False,
                "errors": form.errors.get_json_data()
            }, status=400)

    else:
        form = ReviewForm(instance=review)

    return render(request, "games/edit_review.html", {
        "form": form,
        "review": review
    })


@login_required
@never_cache
def library(request):
    return render(request, 'games/library.html', {
        'steam_sync': sync_status(SteamAccount.objects.filter(user=request.user).first()),
    })

@login_required
@never_cache
@require_GET
def library_data(request):

    library_entries = list(
        LibraryEntry.objects
        .filter(user=request.user)
        .select_related("game")
        .order_by("game__title", "pk")
    )

    steam_entries = list(
        SteamOwnedGame.objects
        .filter(steam_account__user=request.user)
        .select_related("game")
        .order_by("steam_app_id")
    )
    products = load_steam_products(
        {entry.steam_app_id for entry in steam_entries} | {entry.game.steam_id for entry in library_entries}
    )

    steam_account = (
        SteamAccount.objects
        .filter(user=request.user)
        .only("last_synced_at")
        .first()
    )

    if not steam_account:
        missing_steam_playtime = "Not connected"
    elif not steam_account.last_synced_at:
        missing_steam_playtime = "Not synced"
    else:
        missing_steam_playtime = "Not in Steam Library"

    games = []

    gamehub_games_by_id = {}
    demo_access = community_demo_viewer(request)

    # Build the GameHub library
    for entry in library_entries:

        if entry.game_id in gamehub_games_by_id:
            continue

        game_data = {
            "id": entry.game_id,
            "title": entry.game.title,
            "genre": entry.game.genre or "Unknown",
            "image": visible_game_cover(entry.game.background_image, demo_access) or "",

            "status": entry.status,
            "status_display": entry.get_status_display(),
            "added_at": entry.added_at,

            "playtime_minutes": None,
            "playtime_hours": None,
            "playtime_display": missing_steam_playtime,

            "is_on_steam": False,
            "product_type_label": product_type_label(products.get(entry.game.steam_id)),

            "details_url": reverse(
                "game_detail",
                kwargs={"game_id": entry.game_id}
            ),

            "edit_url": reverse(
                "edit_library_entry",
                kwargs={"game_id": entry.game_id}
            ),

            "remove_url": reverse(
                "remove_from_library",
                kwargs={"game_id": entry.game_id}
            ),

            "steam_url": None,
        }

        gamehub_games_by_id[entry.game_id] = game_data

        games.append(game_data)

    steam_catalog_games, steam_matches = library_matches(library_entries, steam_entries, products)
    offline = bool(demo_access and demo_runtime(request).complete)

    # Merge Steam games with existing GameHub entries
    for steam_entry in steam_entries:

        product = products.get(steam_entry.steam_app_id)
        playtime_minutes = steam_entry.playtime_minutes
        playtime_hours = steam_entry.playtime_hours
        if playtime_hours is None:
            playtime_display = "Unavailable"
        elif 0 < playtime_minutes < 60:
            playtime_display = f"{playtime_minutes} min"
        else:
            unit = "hour" if playtime_hours == 1 else "hours"
            playtime_display = f"{playtime_hours:g} {unit}"

        # Generate the Steam store URL
        steam_url = None if offline else (
            f"https://store.steampowered.com/"
            f"app/{steam_entry.steam_app_id}/"
        )

        # Generate the Steam cover URL
        steam_image = "" if offline else (
            "https://shared.fastly.steamstatic.com/"
            f"store_item_assets/steam/apps/{steam_entry.steam_app_id}/"
            "library_600x900.jpg"
        )

        steam_data = {
            "steam_name": steam_entry.name,
            "community_url": None if non_game_product_type(product) else external_group_url(
                request, steam_entry.steam_app_id, steam_entry.name, steam=True,
            ),
            "is_on_steam": True,
            "steam_app_id": steam_entry.steam_app_id,
            "product_type_label": product_type_label(product),
            "playtime_minutes": playtime_minutes,
            "playtime_hours": playtime_hours,
            "playtime_display": playtime_display,
            "steam_url": steam_url,
        }

        game_data = gamehub_games_by_id.get(steam_matches.get(steam_entry.steam_app_id))

        # Update an existing card instead of creating a duplicate
        if game_data:
            game_data.update(steam_data, image=game_data["image"] or steam_image)
            continue

        # Create a separate card only when no GameHub entry matches
        catalog_game = steam_catalog_games[steam_entry.steam_app_id]

        if catalog_game:
            title = catalog_game.title
            genre = catalog_game.genre or "Unknown"
            image = visible_game_cover(catalog_game.background_image, demo_access) or steam_image

            details_url = reverse(
                "game_detail",
                kwargs={"game_id": catalog_game.id}
            )
        else:
            title = steam_entry.name
            genre = "Steam Game"
            image = steam_image
            details_url = None

        games.append({
            "id": f"steam-{steam_entry.steam_app_id}",

            "title": title,
            "genre": genre,
            "image": image,

            "status": None,
            "status_display": "Not Added",
            "added_at": None,

            "add_to_library_url": reverse(
                "add_steam_game_to_library",
                kwargs={"steam_id": steam_entry.steam_app_id}
            ),

            "details_url": details_url,
            "edit_url": None,
            "remove_url": None,

            **steam_data,
        })

    # Sort all games alphabetically
    games.sort(
        key=lambda game: game["title"].casefold()
    )

    status_choices = [
        {"value": value, "label": label}
        for value, label in LibraryEntry._meta.get_field(
            "status"
        ).choices
    ]

    return JsonResponse({
        "games": games,
        "status_choices": status_choices,
    })

@login_required
@require_POST
def add_to_library(request, game_id):
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    try:
        entry, created = add_catalog_game(request.user, game_id)
    except OperationalError as error:
        return _library_write_unavailable(error, is_ajax)
    if entry is None:
        raise Http404("Game not found.")

    if is_ajax:
        return JsonResponse({
            "success": True,
            "created": created,
            "library_status": entry.status,
            "message": (
                "Game added to library."
                if created
                else "Game is already in your library."
            )
        })

    return redirect("library")


@login_required
@require_POST
def add_steam_game_to_library(request, steam_id):
    # Find the Steam game in the current user's Steam library.
    steam_entry = (
        SteamOwnedGame.objects
        .filter(
            steam_account__user=request.user,
            steam_app_id=steam_id
        )
        .first()
    )

    if not steam_entry:
        return JsonResponse({
            "success": False,
            "error": "Steam game not found in your library."
        }, status=404)

    try:
        game, _ = import_game_from_steam(steam_id)
    except CatalogConflict:
        return JsonResponse({"success": False, "error": "The catalog identity needs review."}, status=409)
    except OperationalError as error:
        return _library_write_unavailable(error, True)
    except (requests.RequestException, ValueError, KeyError):
        return JsonResponse({"success": False, "error": "Unable to import the Steam game."}, status=502)
    if game is None:
        return JsonResponse({"success": False, "error": "Game details could not be retrieved from Steam."}, status=404)
    if not steam_catalog_link_matches(game, steam_id, exact_required=True):
        return JsonResponse({
            "success": False,
            "error": "The catalog entry could not be verified for this Steam product."
        }, status=502)

    # Link the Steam entry and create the personal library entry.
    try:
        library_entry, created = add_catalog_game(request.user, game.pk, steam_entry=steam_entry)
    except OperationalError as error:
        return _library_write_unavailable(error, True)
    if library_entry is None:
        return JsonResponse({"success": False, "error": "Game not found."}, status=404)

    return JsonResponse({
        "success": True,
        "created": created,
        "game_id": game.id,
        "title": game.title,
        "status": library_entry.status,
        "status_display": library_entry.get_status_display(),

        "edit_url": reverse(
            "edit_library_entry",
            kwargs={"game_id": game.id}
        ),

        "remove_url": reverse(
            "remove_from_library",
            kwargs={"game_id": game.id}
        ),

        "message": (
            "Game added to your GameHub library."
            if created
            else "Game is already in your GameHub library."
        )
    })


@require_POST
@login_required
def remove_from_library(request, game_id):
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    entries = LibraryEntry.objects.filter(user=request.user, game_id=game_id)
    try:
        deleted, _ = write_catalog(entries.delete)
    except OperationalError as error:
        return _library_write_unavailable(error, is_ajax)
    if not deleted:
        raise Http404("Library entry not found.")
    if is_ajax:
        return JsonResponse({
            "success": True,
            "message": "Game removed from library."
        })

    return redirect("library")

@login_required
def edit_library_entry(request, game_id):
    library_entry = get_object_or_404(
        LibraryEntry,
        user=request.user,
        game_id=game_id
    )

    is_ajax = (
        request.headers.get("X-Requested-With")
        == "XMLHttpRequest"
    )

    if request.method == "POST":
        form = LibraryEntryForm(
            request.POST,
            instance=library_entry
        )

        if form.is_valid():
            status = form.cleaned_data["status"]
            entries = LibraryEntry.objects.filter(pk=library_entry.pk, user=request.user, game_id=game_id)
            try:
                updated = write_catalog(lambda: entries.update(status=status))
            except OperationalError as error:
                return _library_write_unavailable(error, is_ajax)
            if not updated:
                raise Http404("Library entry not found.")
            library_entry.status = status

            if is_ajax:
                return JsonResponse({
                    "success": True,
                    "status": status,
                    "status_display": library_entry.get_status_display()
                })

            return redirect("library")

        if is_ajax:
            return JsonResponse({
                "success": False,
                "errors": form.errors.get_json_data()
            }, status=400)

    else:
        form = LibraryEntryForm(instance=library_entry)

    return render(request, "games/edit_library_entry.html", {
        "form": form,
        "library_entry": library_entry
    })


def search_games(request):
    query = request.GET.get('q', '')

    if query:
        games = Game.objects.filter(
            title__icontains=query
        )[:5]
    else:
        games = []

    results = []

    for game in games:
        results.append({
            'id': game.id,
            'title': game.title,
            'genre': game.genre,
            'release_year': game.release_year
        })

    return JsonResponse({
        'games': results
    })




def _external_search_cards(source, fetch, query, key):
    cache_key = f"gamehub_unified_search_v3:{source}:{key}"
    cards = cache.get(cache_key)
    if cards is not None:
        return cards
    retry_key = cache_key + ":retry"
    if cache.get(retry_key):
        return None

    try:
        games = fetch(query, limit=10)
        if not isinstance(games, list):
            raise ValueError("Invalid external search results.")
        cards = [_external_search_card(source, row) for row in games]
    except (requests.RequestException, ValueError, TypeError, KeyError) as error:
        delay = provider_retry_seconds(error, timezone.now()) or 15
        cache.set(retry_key, True, timeout=delay)
        return None
    cache.set(cache_key, cards, timeout=300)
    return cards


def _external_search_card(source, row):
    game_id = row.get("id") if isinstance(row, dict) else None
    if type(game_id) is not int or not 0 < game_id <= 2**63 - 1:
        raise ValueError("Invalid external search identifier.")
    if source == "igdb":
        values = igdb_game_defaults(row)
        slug = row.get("slug")
        store_url = (f"https://www.igdb.com/games/{slug}"
                     if isinstance(slug, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug) else None)
        title, genre, developer, year, image = (
            values["title"], values["genre"], values["developer"], values["release_year"] or "", values["background_image"],
        )
    else:
        title = row.get("title")
        if not isinstance(title, str) or not title.strip() or game_id > 2**32 - 1:
            raise ValueError("Invalid Steam search result.")
        genre, developer, year, image = "Unknown", "Unknown", "", row.get("image", "")
        store_url = f"https://store.steampowered.com/app/{game_id}/"
    return {
        "id": game_id, "title": title, "genre": genre, "developer": developer, "release_year": year,
        "image": image if isinstance(image, str) else "", "url": None, "store_url": store_url, "source": source,
    }


def _local_search_card(game, demo_access):
    return {
        "id": game.pk, "title": game.title, "genre": game.genre, "developer": game.developer,
        "release_year": game.release_year, "image": visible_game_cover(game.background_image, demo_access),
        "url": reverse("game_detail", kwargs={"game_id": game.pk}), "source": "local",
    }


def _search_page_response(page, cards, genres, *, external_unavailable=False):
    return JsonResponse({
        "games": cards, "genres": genres, "count": page.paginator.count,
        "page": page.number, "total_pages": page.paginator.num_pages,
        "external_unavailable": external_unavailable, "has_next": page.has_next(),
    })


def search_results(request):
    query = request.GET.get("q", "").strip()
    genre = request.GET.get("genre", "").strip()
    sort = request.GET.get("sort", "title")
    orderings = {
        "newest": ("-release_year", "title", "pk"),
        "oldest": ("release_year", "title", "pk"),
        "title": ("title", "pk"),
    }
    if sort not in orderings:
        sort = "title"

    genres = list(Game.objects.exclude(genre="").order_by("genre").values_list("genre", flat=True).distinct())
    games = Game.objects.order_by(*orderings[sort])
    if query:
        games = games.filter(title__icontains=query)
    if genre:
        games = games.filter(genre=genre)

    page_number = request.GET.get("page", 1)
    if request.GET.get("format") != "json":
        return render(request, "games/games_list.html", {
            **(_catalog_highlights(explore=True) if request.user.is_authenticated else {}),
            "query": query, "genre": genre, "genres": genres, "sort": sort,
            "page_obj": Paginator(games, 12).get_page(page_number),
        })

    demo_access = community_demo_viewer(request)
    if not query or request.GET.get("scope") == "local":
        page = Paginator(games, 12).get_page(page_number)
        return _search_page_response(page, [_local_search_card(game, demo_access) for game in page], genres)

    results = []
    seen_igdb = {}
    seen_steam_ids = set()
    local_steam_aliases = set()

    def normalize_title(title):
        return " ".join((title or "").casefold().split())

    # 1. SQLITE
    for game in games:
        results.append(_local_search_card(game, demo_access))

        if game.igdb_id:
            seen_igdb[game.igdb_id] = game.steam_id

        if game.steam_id:
            seen_steam_ids.add(game.steam_id)
            if not game.igdb_id:
                local_steam_aliases.add(game.steam_id)

    external_unavailable = False
    # Only search external APIs when there is a query
    # and no active genre filter.
    if query and not genre and not (demo_access and demo_runtime(request).complete):
        key = sha256(query.casefold().encode()).hexdigest()
        external_results = []
        for source, fetch in (("igdb", search_igdb_games), ("steam", search_steam_games)):
            cards = _external_search_cards(source, fetch, query, key)
            if cards is None:
                external_unavailable = True
            else:
                external_results.extend(cards)

        external_steam_ids = {item["id"] for item in external_results if item["source"] == "steam"}
        aliases = confirmed_steam_igdb_links(local_steam_aliases | external_steam_ids) if external_results else {}
        for app_id in local_steam_aliases & aliases.keys():
            seen_igdb.setdefault(aliases[app_id], app_id)

        # Prefer the local catalog when a provider result has the same confirmed identity.
        for item in external_results:
            source = item["source"]
            external_id = item["id"]

            if source == "igdb":
                if external_id in seen_igdb:
                    continue
                seen_igdb[external_id] = None

            if source == "steam":
                if external_id in seen_steam_ids:
                    continue
                igdb_id = aliases.get(external_id)
                if igdb_id in seen_igdb and seen_igdb[igdb_id] in (None, external_id):
                    continue
                seen_steam_ids.add(external_id)

            results.append(item)

    # 5. SORT RESULTS
    search_key = normalize_title(query)

    def sort_key(game):
        title_key = normalize_title(game["title"])

        exact_match = title_key == search_key
        starts_with = title_key.startswith(search_key)

        if sort == "newest":
            return (
                not exact_match,
                not starts_with,
                -(game["release_year"] or 0),
                title_key,
            )

        if sort == "oldest":
            return (
                not exact_match,
                not starts_with,
                game["release_year"] or 9999,
                title_key,
            )

        return (
            not exact_match,
            not starts_with,
            title_key,
        )


    results.sort(key=sort_key)
    page = Paginator(results, 12).get_page(page_number)
    cards = []
    products = load_steam_products(item["id"] for item in page.object_list if item["source"] == "steam")
    for item in page.object_list:
        steam = item["source"] == "steam"
        if item["source"] == "igdb" or (steam and not non_game_product_type(products.get(item["id"]))):
            link = external_group_url(request, item["id"], item["title"], steam=steam)
            if link:
                item = {**item, "community_url": link}
        cards.append(item)
    response = _search_page_response(page, cards, genres, external_unavailable=external_unavailable)
    add_never_cache_headers(response)
    return response




@login_required
@require_GET
@never_cache
def profile(request):
    if request.headers.get("X-GameHub-Account", str(request.user.pk)) != str(request.user.pk):
        return HttpResponseForbidden()
    fragment = request.GET.get("fragment")
    if fragment == "statistics":
        return render(request, "games/_profile_statistics.html", {"stats": profile_statistics(request.user)})
    reviews = Review.objects.filter(user=request.user).select_related("game").only(
        "game__title", "rating", "comment", "created_at",
    ).order_by("-created_at", "-pk")
    pages = {
        "user_reviews": Paginator(reviews, 5).get_page(request.GET.get("review_page", "1")[:10]),
        "activity": recent_activity(request.user, request.GET.get("activity_page", "1")[:10]),
    }
    if fragment in {"activity", "reviews"}:
        return render(request, f"games/_profile_{fragment}.html", pages)

    user_profile, _ = UserProfile.objects.get_or_create(user=request.user)
    library = LibraryEntry.objects.filter(user=request.user).select_related("game").only(
        "game__title", "status",
    ).order_by("-added_at", "-pk")
    context = {
        **pages,
        "user_profile": user_profile,
        "library_entries": library[:5],
        "stats": profile_statistics(request.user),
        "compatibility_settings_available": demo_viewer(request),
    }
    return render(request, "games/profile.html", context)

@login_required
def edit_profile(request):
    user_profile, created = UserProfile.objects.get_or_create(
        user=request.user
    )

    if request.method == "POST":
        user_form = UserEditForm(
            request.POST,
            instance=request.user
        )

        profile_form = UserProfileForm(
            request.POST,
            request.FILES,
            instance=user_profile
        )

        is_ajax = (
            request.headers.get("X-Requested-With")
            == "XMLHttpRequest"
        )

        user_valid = user_form.is_valid()
        profile_valid = profile_form.is_valid()

        if user_valid and profile_valid:
            user_form.save()
            edited_profile = profile_form.save(commit=False)
            edited_profile.save(update_fields=profile_form._meta.fields)

            if is_ajax:
                return JsonResponse({
                    "success": True,
                    "message": "Profile updated successfully!",
                    "redirect_url": reverse("profile")
                })

            return redirect("profile")

        if is_ajax:
            errors = {}

            for field, messages in user_form.errors.get_json_data().items():
                errors[field] = messages

            for field, messages in profile_form.errors.get_json_data().items():
                errors[field] = messages

            return JsonResponse({
                "success": False,
                "message": "Please correct the errors below.",
                "errors": errors
            }, status=400)

    else:
        user_form = UserEditForm(instance=request.user)
        profile_form = UserProfileForm(instance=user_profile)

    return render(request, "games/edit_profile.html", {
        "user_form": user_form,
        "profile_form": profile_form
    })


@never_cache
@require_POST
def rating_permission(request, user_id):
    if not local_game_access(request) or demo_pair(request, user_id):
        raise Http404
    if request.POST.get("owner") != str(request.user.pk):
        raise PermissionDenied
    try:
        write_friendship(lambda: set_permission(request.user.pk, user_id, request.POST))
    except OperationalError as error:
        return database_busy_response(error, message="Sharing settings are busy. Please try again.")
    if request.POST.get("origin") == "privacy" and request.POST.get("choice") == "withdraw":
        return redirect("privacy_settings")
    return redirect(reverse("public_profile", args=[user_id]) + "#compare-games")


@login_required
@never_cache
@require_GET
def privacy_settings(request):
    if not local_game_access(request):
        raise Http404
    grants = [
        (friend, pair_id, mutual) for friend, pair_id, mutual in comparison_grants(request.user.pk)
        if not demo_pair(request, friend.pk)
    ]
    return render(request, "games/privacy_settings.html", {"grants": grants})


@login_required
@never_cache
def public_profile(request, user_id):
    # Намираме потребителя
    profile_user = get_object_or_404(User, id=user_id)

    # Информация за профила
    user_profile = UserProfile.objects.filter(
        user=profile_user
    ).first()

    # Ревюта
    user_reviews = Review.objects.filter(
        user=profile_user
    ).select_related("game").order_by("-created_at")

    # Лична библиотека
    library_entries = LibraryEntry.objects.filter(
        user=profile_user
    ).select_related("game")

    # Проверяваме приятелството между двамата потребители
    friendship = None
    friendship_status = "none"

    if request.user != profile_user:
        friendship = FriendRequest.objects.filter(
            Q(sender=request.user, receiver=profile_user) |
            Q(sender=profile_user, receiver=request.user)
        ).order_by("-created_at").first()

        if friendship:
            if friendship.status == FriendRequest.Status.ACCEPTED:
                friendship_status = "friends"

            elif friendship.status == FriendRequest.Status.PENDING:
                if friendship.sender_id == request.user.id:
                    friendship_status = "sent"
                else:
                    friendship_status = "received"

    games_page = Paginator(library_entries.order_by("-added_at", "-pk"), 5).get_page(
        request.GET.get("games", "1")[:10]
    )
    reviews_page = Paginator(user_reviews.order_by("-created_at", "-pk"), 3).get_page(
        request.GET.get("reviews", "1")[:10]
    )
    context = {
        "profile_user": profile_user,
        "user_profile": user_profile,
        "user_reviews": reviews_page,
        "library_entries": games_page,
        "reviews_count": reviews_page.paginator.count,
        "games_count": games_page.paginator.count,
        "friendship": friendship,
        "friendship_status": friendship_status,
    }

    if friendship_status == "friends" and local_game_access(request) and not demo_pair(request, user_id):
        context["rating_comparison"] = comparison(request.user.pk, user_id)
    if friendship_status == "friends" and demo_pair(request, user_id):
        accepted = accepted_friendship(request.user.pk, user_id)
        if accepted:
            context["compatibility_sharing"] = sharing_state(accepted, request.user.pk)
            context["compatibility_report_categories"] = CompatibilityReport.Category.choices
            response = render(request, "games/public_profile.html", context)
            add_never_cache_headers(response)
            return response
    return render(request, "games/public_profile.html", context)



@login_required
@require_POST
def delete_review_from_profile(request, review_id):

    # Проверяваме дали потребителят има право да трие ревюта
    if not request.user.has_perm('games.delete_review'):
        raise PermissionDenied

    # Намираме ревюто
    review = get_object_or_404(Review, id=review_id)

    # Запазваме ID на автора преди изтриването
    profile_user_id = review.user_id

    # Изтриваме ревюто
    review.delete()

    # Връщаме администратора в публичния профил
    return redirect('public_profile', user_id=profile_user_id)


@require_POST
def import_igdb_game(request, igdb_id):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in to import games."}, status=401)

    try:
        game, created = import_game_from_igdb(igdb_id)

        if game is None:
            return JsonResponse(
                {"error": "Game not found on IGDB."},
                status=404
            )

        return JsonResponse({
            "success": True,
            "created": created,
            "game_id": game.id,
            "url": reverse(
                "game_detail",
                kwargs={"game_id": game.id}
            )
        })

    except CatalogConflict:
        return JsonResponse({"error": "The catalog identity needs review."}, status=409)
    except OperationalError as error:
        return database_busy_response(error, payload={"error": "The catalog is busy right now. Please try again."})
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return JsonResponse(
            {"error": "IGDB is temporarily unavailable."},
            status=503
        )


@require_POST
def import_steam_game(request, steam_id):
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Sign in to import games."}, status=401)

    try:
        game, created = import_game_from_steam(steam_id)

        if game is None:
            return JsonResponse(
                {
                    "success": False,
                    "error": "Game not found on Steam.",
                },
                status=404,
            )

        return JsonResponse({
            "success": True,
            "created": created,
            "game_id": game.id,
            "url": reverse(
                "game_detail",
                kwargs={"game_id": game.id}
            ),
        })

    except CatalogConflict:
        return JsonResponse({"success": False, "error": "The catalog identity needs review."}, status=409)
    except OperationalError as error:
        return database_busy_response(error, payload={"success": False, "error": "The catalog is busy right now. Please try again."})
    except (requests.RequestException, ValueError, KeyError):
        return JsonResponse(
            {
                "success": False,
                "error": "Unable to import the Steam game.",
            },
            status=502,
        )


@login_required
@require_POST
def send_friend_request(request, user_id):
    User = get_user_model()

    receiver = get_object_or_404(User, pk=user_id)

    # Prevent users from sending requests to themselves
    if receiver == request.user:
        messages.error(
            request,
            "You cannot send a friend request to yourself."
        )
        return redirect("public_profile", user_id=receiver.id)

    # Check for an existing outgoing request
    existing_request = FriendRequest.objects.filter(
        sender=request.user,
        receiver=receiver
    ).first()

    if existing_request:

        if existing_request.status == FriendRequest.Status.ACCEPTED:
            messages.info(
                request,
                "You are already friends with this user."
            )

        elif existing_request.status == FriendRequest.Status.PENDING:
            messages.info(
                request,
                "You have already sent a friend request."
            )

        elif existing_request.status == FriendRequest.Status.REJECTED:
            # Reuse the rejected request instead of creating a duplicate
            existing_request.status = FriendRequest.Status.PENDING
            existing_request.save(update_fields=["status"])

            messages.success(
                request,
                "Friend request sent successfully."
            )

        return redirect("public_profile", user_id=receiver.id)

    # Check for an existing incoming request
    reverse_request = FriendRequest.objects.filter(
        sender=receiver,
        receiver=request.user
    ).first()

    if reverse_request:

        if reverse_request.status == FriendRequest.Status.ACCEPTED:
            messages.info(
                request,
                "You are already friends with this user."
            )

        elif reverse_request.status == FriendRequest.Status.PENDING:
            messages.info(
                request,
                "This user has already sent you a friend request."
            )

        elif reverse_request.status == FriendRequest.Status.REJECTED:
            # Reuse the rejected request as a new outgoing request
            reverse_request.delete()

            FriendRequest.objects.create(
                sender=request.user,
                receiver=receiver
            )

            messages.success(
                request,
                "Friend request sent successfully."
            )

        return redirect("public_profile", user_id=receiver.id)

    # Create a new friend request
    FriendRequest.objects.create(
        sender=request.user,
        receiver=receiver
    )

    messages.success(
        request,
        "Friend request sent successfully."
    )

    return redirect("public_profile", user_id=receiver.id)


@login_required
@require_POST
def accept_friend_request(request, request_id):
    with transaction.atomic():
        friend_request = get_object_or_404(
            FriendRequest.objects.select_for_update(),
            pk=request_id,
            receiver=request.user,
            status=FriendRequest.Status.PENDING
        )

        friend_request.status = FriendRequest.Status.ACCEPTED
        friend_request.save(update_fields=["status"])

    messages.success(
        request,
        "Friend request accepted successfully."
    )

    return redirect("friend_requests_page")

@login_required
@require_POST
def decline_friend_request(request, request_id):
    with transaction.atomic():
        friend_request = get_object_or_404(
            FriendRequest.objects.select_for_update(),
            pk=request_id,
            receiver=request.user,
            status=FriendRequest.Status.PENDING
        )

        friend_request.status = FriendRequest.Status.REJECTED
        friend_request.save(update_fields=["status"])

    messages.success(
        request,
        "Friend request declined."
    )

    return redirect("friend_requests_page")


@login_required
def friend_requests_page(request):
    pending_requests = (
        FriendRequest.objects
        .filter(
            receiver=request.user,
            status=FriendRequest.Status.PENDING
        )
        .select_related("sender")
        .order_by("-created_at")
    )

    return render(
        request,
        "games/friend_requests.html",
        {
            "pending_requests": pending_requests
        }
    )

@login_required
def find_friends(request):
    User = get_user_model()

    query = request.GET.get("q", "").strip()

    users = User.objects.exclude(
        pk=request.user.pk
    ).order_by("username")

    if query:
        users = users.filter(
            Q(username__icontains=query)
        )

    return render(
        request,
        "games/find_friends.html",
        {
            "users": users,
            "query": query,
        }
    )


@login_required
@never_cache
def my_friends(request):
    # Get all accepted friendships involving the current user
    friendships = FriendRequest.objects.filter(
        Q(sender=request.user) |
        Q(receiver=request.user),
        status=FriendRequest.Status.ACCEPTED
    ).select_related(
        "sender",
        "receiver",
        "sender__profile",
        "receiver__profile"
    ).order_by("-created_at")

    # Build the friends list
    friends = []

    for friendship in friendships:
        if friendship.sender_id == request.user.id:
            friend = friendship.receiver
        else:
            friend = friendship.sender

        friends.append(friend)

    return render(
        request,
        "games/my_friends.html",
        {
            "friends": friends,
            "friends_count": len(friends),
        }
    )

@login_required
@require_POST
def cancel_friend_request(request, request_id):
    friend_request = get_object_or_404(
        FriendRequest,
        id=request_id,
        sender=request.user,
        status=FriendRequest.Status.PENDING
    )

    friend_request.delete()

    messages.success(
        request,
        "Friend request cancelled successfully."
    )

    return redirect(
        "public_profile",
        user_id=friend_request.receiver_id
    )

@login_required
@require_POST
def remove_friend(request, user_id):
    User = get_user_model()

    friend_user = get_object_or_404(User, pk=user_id)

    def remove():
        friendship = FriendRequest.objects.filter(
            Q(sender=request.user, receiver=friend_user) | Q(sender=friend_user, receiver=request.user),
            status=FriendRequest.Status.ACCEPTED,
        ).first()
        if friendship:
            invalidate_changed_friendship(friendship)
            friendship.delete()
        return friendship is not None

    try:
        removed = write_friendship(remove)
    except OperationalError as error:
        return database_busy_response(error, message="Friendship settings are busy. Please try again.")

    if removed:
        messages.success(
            request,
            "Friend removed successfully."
        )
    else:
        messages.error(
            request,
            "You are not friends with this user."
        )

    return redirect("public_profile", user_id=friend_user.id)


@sensitive_post_parameters()
@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def account_settings(request):
    if not local_game_access(request):
        raise Http404
    action = request.POST.get("action") if request.method == "POST" else None
    if request.method == "POST" and action not in ("email", "password"):
        raise Http404
    user = request.user
    email = AccountEmailForm(user, request.POST if action == "email" else None)
    password = PasswordChangeForm(user, request.POST if action == "password" else None)
    if action == "email" and email.is_valid():
        user.email = email.cleaned_data["email"]
        user.save(update_fields=["email"])
        messages.success(request, "Email updated.")
        return redirect("account_settings")
    if action == "password" and password.is_valid():
        update_session_auth_hash(request, password.save())
        messages.success(request, "Password changed.")
        return redirect("account_settings")
    return render(request, "games/account_settings.html", {
        "email_form": email, "password_form": password,
    })
