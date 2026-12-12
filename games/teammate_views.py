from collections import Counter
from functools import wraps
from itertools import groupby
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import OperationalError
from django.db.models import Count
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.views.decorators.http import require_http_methods, require_safe

from config.error_views import not_found

from .community_models import Moderation
from .http_errors import database_busy_response
from .services.community_access import asset_path
from .services.community_actions import InvalidInput, StaleSubmission
from .services.teammate_access import teammates_demo
from .services.teammate_actions import change_listing_state, configured_positions, create_listing, edit_listing
from .services.teammate_discovery import card_data, discovery_results, library_game_map, visible_listings, with_cards
from .teammate_forms import ListingRevisionForm, PositionForms, TeamEditorForm
from .teammate_models import ListingState, TeamListing
from .teammate_options import MAX_TEAM_SIZE, ROLE_CHOICES, ROLES, GameMode, Playstyle, RoleCategory, TeamObjective


PAGE_SIZE = 12
FRAGMENT_HEADER = "X-Teammates-Fragment"
ADVANCED_FILTERS = ("category", "genre", "objective", "capacity", "places", "community")


def optional(choices, label):
    return forms.ChoiceField(choices=[("", "Any"), *choices], label=label, required=False)


class DiscoveryFilters(forms.Form):
    q = forms.CharField(label="Game or team name", max_length=100, required=False,
                        widget=forms.TextInput(attrs={"placeholder": "Search game or team name", "type": "search"}))
    mode = optional(GameMode.choices, "Game mode")
    playstyle = optional(Playstyle.choices, "Playstyle")
    role = optional(sorted(ROLE_CHOICES, key=lambda item: item[1]), "Available role")
    category = optional(RoleCategory.choices, "Role category")
    genre = optional([], "Primary genre")
    objective = optional(TeamObjective.choices, "Team goal")
    capacity = optional([("small", "2–4 people"), ("medium", "5–8 people"), ("large", "9–12 people")], "Team size")
    places = optional([("1", "At least 1"), ("2", "At least 2"), ("3", "At least 3")], "Open places")
    community = optional([], "Community")
    sort = forms.ChoiceField(label="Sort by", required=False, choices=[
        ("newest", "Newest"), ("updated", "Recently updated"), ("open", "Most open places"), ("game", "Game name"),
    ])

    def __init__(self, data, listings):
        super().__init__(data)
        genres = listings.exclude(game__genre__in=("", "Unknown", "Steam Game")).order_by("game__genre")
        self.fields["genre"].choices += [(genre, genre) for genre in genres.values_list("game__genre", flat=True).distinct()]
        communities = listings.filter(community__isnull=False).order_by("community__name", "community_id")
        self.fields["community"].choices += list(communities.values_list("community_id", "community__name").distinct())
        self.fields["role"].widget.attrs["data-role-select"] = ""


def protected(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            demo = teammates_demo(request)
            if demo is None:
                raise Http404
            response = view(request, *args, demo=demo, **kwargs)
        except Http404 as error:
            response = not_found(request, error)
        except OperationalError as error:
            response = database_busy_response(error, message="Teams are busy. Please try again.")
        add_never_cache_headers(response)
        patch_vary_headers(response, ("Cookie", FRAGMENT_HEADER))
        return response

    return wrapped


def filter_links(base_url, form):
    query = QueryDict(mutable=True)
    for key, value in form.cleaned_data.items():
        if value and not (key == "sort" and value == "newest"):
            query[key] = value
    chips = []
    for key, value in query.items():
        if key == "sort":
            continue
        rest = query.copy()
        rest.pop(key)
        field = form.fields[key]
        label = {str(code): name for code, name in field.choices}.get(value, value) if isinstance(field, forms.ChoiceField) else value
        chips.append((field.label, label, base_url + ("?" + rest.urlencode() if rest else "")))
    return query, chips


@protected
@require_safe
def discover(request, *, demo, mine=False):
    listings = visible_listings(demo)
    form = DiscoveryFilters(request.GET, listings)
    valid_filters = form.is_valid()
    games = library_game_map(request.user, listings) if mine else None
    results = discovery_results(listings, form.cleaned_data, games)
    page = Paginator(with_cards(results), PAGE_SIZE).get_page(request.GET.get("page", "1")[:10])
    cards = [card_data(team, games[team.game_id] if mine else None) for team in page]
    groups = [(game, list(group)) for game, group in groupby(cards, key=lambda card: card["game"])] if mine else []
    base_url = reverse("teammates:my_games" if mine else "teammates:discover")
    query, chips = filter_links(base_url, form)
    suggested_roles = configured_positions().filter(team__in=listings, occupied=False).values("role").annotate(
        total=Count("pk"),
    ).order_by("-total", "role").values_list("role", flat=True)[:4]

    def page_url(number):
        params = query.copy()
        params["page"] = number
        return base_url + "?" + params.urlencode()

    context = {
        "form": form, "invalid_filters": not valid_filters, "mine": mine, "base_url": base_url,
        "advanced_open": any(request.GET.get(key) for key in ADVANCED_FILTERS), "chips": chips,
        "page": page, "cards": cards, "groups": groups, "role_definitions": ROLES, "role_categories": RoleCategory.choices,
        "suggested_roles": [(key, ROLES[key][0]) for key in suggested_roles],
        "previous_url": page_url(page.previous_page_number()) if page.has_previous() else "",
        "next_url": page_url(page.next_page_number()) if page.has_next() else "",
    }
    template = "games/teammates/_discovery.html" if request.headers.get(FRAGMENT_HEADER) == "1" else "games/teammates/discover.html"
    return render(request, template, context)


@protected
@require_safe
def detail(request, team_id, *, demo):
    team = owner_listing(request.user, team_id)
    if team is None:
        team = get_object_or_404(with_cards(visible_listings(demo)).select_related("community"), pk=team_id)
    card = card_data(team)
    return render(request, "games/teammates/detail.html", {
        "card": card, "owner": team.owner_id == request.user.pk, "status_text": listing_status(team),
        "actions": listing_actions(team, card["available"]),
    })


def owner_listing(user, team_id):
    return with_cards(TeamListing.objects.filter(pk=team_id, owner=user)).select_related("community").first()


LISTING_TABS = {
    "all": ("All listings", {}),
    "open": ("Open", {"lifecycle": ListingState.OPEN, "moderation_status": Moderation.APPROVED}),
    "review": ("Under review", {"moderation_status": Moderation.PENDING}),
    "closed": ("Closed", {"lifecycle": ListingState.CLOSED}),
    "archived": ("Archived", {"lifecycle": ListingState.ARCHIVED}),
}
LISTING_ACTIONS = {
    "close": (ListingState.CLOSED, "Close listing", "The team stops accepting requests. Waiting requests will be cancelled."),
    "reopen": (ListingState.OPEN, "Reopen listing", "The listing will accept requests again if a place is available."),
    "archive": (ListingState.ARCHIVED, "Archive listing", "This ends active participation and keeps the listing in your history."),
}


def listing_status(team):
    if team.lifecycle != ListingState.OPEN:
        return team.get_lifecycle_display()
    return {Moderation.PENDING: "Under review", Moderation.REJECTED: "Needs changes", Moderation.APPROVED: "Open"}[
        team.moderation_status
    ]


def listing_actions(team, available):
    if team.lifecycle == ListingState.ARCHIVED:
        return []
    actions = ["archive"]
    if team.lifecycle == ListingState.OPEN:
        actions.insert(0, "close")
    elif team.moderation_status == Moderation.APPROVED and available:
        actions.insert(0, "reopen")
    return [(action, LISTING_ACTIONS[action][1], LISTING_ACTIONS[action][2]) for action in actions]


@protected
@require_safe
def my_listings(request, *, demo):
    scope = request.GET.get("status", "all")
    if scope not in LISTING_TABS:
        scope = "all"
    listings = TeamListing.objects.filter(owner=request.user, **LISTING_TABS[scope][1])
    if scope == "review":
        listings = listings.exclude(lifecycle=ListingState.ARCHIVED)
    page = Paginator(with_cards(listings.order_by("-updated_at", "-pk")), PAGE_SIZE).get_page(request.GET.get("page", "1")[:10])
    cards = [(card_data(team), listing_status(team)) for team in page]
    return render(request, "games/teammates/my_listings.html", {
        "scope": scope, "tabs": [(key, title) for key, (title, _) in LISTING_TABS.items()], "cards": cards, "page": page,
    })


@protected
@require_http_methods(["GET", "HEAD", "POST"])
def editor(request, team_id=None, *, demo):
    team = owner_listing(request.user, team_id) if team_id is not None else None
    if team_id is not None and (team is None or team.lifecycle == ListingState.ARCHIVED):
        raise Http404
    data = request.POST if request.method == "POST" else None
    if team:
        game_locked = team.participations.exists()
        initial = {field: getattr(team, field) for field in TeamEditorForm.base_fields if hasattr(team, field)}
        initial.update(revision=team.updated_at.isoformat())
        counts = Counter(position.role for position in team.team_positions)
    else:
        game_locked = False
        initial = {"mode": GameMode.CUSTOM, "playstyle": Playstyle.CASUAL, "owner_role": "general_player",
                   "submission_id": uuid4()}
        counts = {"general_player": 1}
    form = TeamEditorForm(data, team=team, game_locked=game_locked, initial=initial)
    positions = PositionForms(data, initial=[{"role": role, "count": count} for role, count in counts.items()],
                              prefix="positions")
    status = 200
    if data is not None:
        valid_form, valid_positions = form.is_valid(), positions.is_valid()
        status = 400
        if valid_form and valid_positions:
            try:
                if team:
                    result = edit_listing(request.user, team.pk, form.draft(), positions.role_counts, form.cleaned_data["revision"])
                else:
                    result = create_listing(request.user, form.draft(), positions.role_counts, form.cleaned_data["submission_id"])
            except StaleSubmission as error:
                form.add_error(None, str(error))
                status = 409
            except (InvalidInput, ValidationError) as error:
                form.add_error(None, ValidationError(error.messages) if isinstance(error, ValidationError) else str(error))
            else:
                if team and result.updated_at == team.updated_at:
                    messages.info(request, "Your listing already has those details.")
                else:
                    messages.success(request, "Your listing was sent for review.")
                return redirect("teammates:detail", team_id=result.pk)
    return render(request, "games/teammates/editor.html", {
        "form": form, "positions": positions, "team": team, "game_locked": game_locked,
        "games": {pk: {"title": game.title, "cover": asset_path(game.background_image),
                       "genre": "" if game.genre in {"Unknown", "Steam Game"} else game.genre}
                  for pk, game in form.games.items()},
        "roles": ROLES, "role_categories": RoleCategory.choices,
        "suggested_roles": [(role, ROLES[role][0]) for role in ("general_player", "flex", "support")],
        "max_team_size": MAX_TEAM_SIZE,
    }, status=status)


@protected
@require_http_methods(["GET", "HEAD", "POST"])
def manage_listing(request, team_id, action, *, demo):
    team = owner_listing(request.user, team_id)
    if team is None or action not in LISTING_ACTIONS:
        raise Http404
    state, label, explanation = LISTING_ACTIONS[action]
    data = request.POST if request.method == "POST" else None
    form = ListingRevisionForm(data, initial={"revision": team.updated_at.isoformat()})
    status = 200
    if data is not None:
        status = 400
        if form.is_valid():
            try:
                result = change_listing_state(request.user, team.pk, state, form.cleaned_data["revision"])
            except StaleSubmission as error:
                form.add_error(None, str(error))
                status = 409
            except InvalidInput as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, f"Your listing is now {result.get_lifecycle_display().lower()}.")
                return redirect("teammates:detail", team_id=team.pk)
    return render(request, "games/teammates/confirm.html", {
        "team": team, "form": form, "label": label, "explanation": explanation,
    }, status=status)
