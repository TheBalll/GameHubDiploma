from functools import wraps
from itertools import groupby

from django import forms
from django.core.paginator import Paginator
from django.db import OperationalError
from django.db.models import Count
from django.http import Http404, QueryDict
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.views.decorators.http import require_safe

from config.error_views import not_found

from .http_errors import database_busy_response
from .services.teammate_access import teammates_demo
from .services.teammate_actions import configured_positions
from .services.teammate_discovery import card_data, discovery_results, library_game_map, visible_listings, with_cards
from .teammate_options import ROLE_CHOICES, ROLES, GameMode, Playstyle, RoleCategory, TeamObjective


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
        "page": page, "cards": cards, "groups": groups, "role_definitions": ROLES,
        "suggested_roles": [(key, ROLES[key][0]) for key in suggested_roles],
        "previous_url": page_url(page.previous_page_number()) if page.has_previous() else "",
        "next_url": page_url(page.next_page_number()) if page.has_next() else "",
    }
    template = "games/teammates/_discovery.html" if request.headers.get(FRAGMENT_HEADER) == "1" else "games/teammates/discover.html"
    return render(request, template, context)


@protected
@require_safe
def detail(request, team_id, *, demo):
    team = get_object_or_404(with_cards(visible_listings(demo)).select_related("community"), pk=team_id)
    return render(request, "games/teammates/detail.html", {"card": card_data(team)})
