from collections import Counter
from functools import wraps
from itertools import groupby
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation, ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Count, Prefetch, Q
from django.http import Http404, HttpResponseBadRequest, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers, patch_vary_headers
from django.utils.crypto import salted_hmac
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from config.error_views import forbidden, not_found, server_error

from .community_models import Community, Moderation
from .http_errors import database_busy_response
from .models import Game
from .services.community_access import asset_path
from .services.community_actions import InvalidInput, StaleSubmission
from .services.community_catalog import catalog_picker, eligible_games, related_game_ids
from .services.database import is_sqlite_busy
from .services.teammate_access import active_demo_ids, moderated_listings, practice_team, teammates_demo
from .services.teammate_actions import (
    ListingDraft, change_listing_state, change_participation, configured_positions, create_listing, edit_listing, submit_request,
)
from .services.teammate_builder import PRACTICE_GOALS, PRACTICE_STYLES, builder_catalog, builder_templates
from .services.teammate_discovery import card_data, discovery_results, library_game_map, practice_cards, visible_listings, with_cards
from .services.teammate_fit import playstyle_fit
from .services.teammate_moderation import report_listing
from .services.teammate_participation import participation_row, waiting_requests
from .services.teammate_preferences import read_answers, remember_answers
from .teammate_forms import FitPreferences, ListingRevisionForm, ParticipationRequestForm, PositionForms, TeamEditorForm, TeamReportForm
from .teammate_models import ACTIVE_PARTICIPATION, ListingState, ParticipationState, TeamListing, TeamParticipation, TeamReport
from .teammate_options import MAX_TEAM_SIZE, ROLE_CHOICES, ROLES, GameMode, Playstyle, RoleCategory, TeamObjective


PAGE_SIZE = 12
FRAGMENT_HEADER = "X-Teammates-Fragment"
ADVANCED_FILTERS = ("category", "genre", "objective", "capacity", "places", "community")


def optional(choices, label):
    return forms.ChoiceField(choices=[("", "Any"), *choices], label=label, required=False)


class GameScope(forms.Form):
    game = forms.IntegerField(label="Game", min_value=1, max_value=2**63 - 1, required=False)

    def clean_game(self):
        game_id = self.cleaned_data["game"]
        if game_id is None:
            return None
        game = Game.objects.filter(pk=game_id).first()
        if game is None:
            raise ValidationError("This game is no longer in the demo catalog.")
        return game


class DiscoveryFilters(GameScope):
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
        communities = Community.objects.filter(is_active=True).order_by("name", "pk")
        self.fields["community"].choices += list(communities.values_list("pk", "name"))
        self.fields["role"].widget.attrs["data-role-select"] = ""


def protected(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            demo = teammates_demo(request)
            if demo is None or any(isinstance(value, int) and not 0 < value < 2**63 for value in kwargs.values()):
                raise Http404
            response = view(request, *args, demo=demo, **kwargs)
        except Http404 as error:
            response = not_found(request, error)
        except PermissionDenied as error:
            response = forbidden(request, error)
        except (BadRequest, SuspiciousOperation):
            response = HttpResponseBadRequest("This request is not valid. Reload the page and try again.")
        except DatabaseError as error:
            if is_sqlite_busy(error):
                message = "Teams are busy. Please try again."
                wants_json = request.get_preferred_type(("text/html", "application/json")) == "application/json"
                response = database_busy_response(error, message=message, payload={"error": message} if wants_json else None)
            else:
                response = server_error(request)
        add_never_cache_headers(response)
        # Keep the origin for Django's CSRF checks on form posts, without the path or query.
        response["Referrer-Policy"] = "strict-origin"
        patch_vary_headers(response, ("Accept", "Cookie", FRAGMENT_HEADER))
        return response

    return wrapped


def navigation_scope(request):
    """Identify a change of demo session without exposing a session key or user ID."""
    identity = f"{request.user.pk}:{request.session.session_key}"
    return salted_hmac("teammates.navigation", identity, algorithm="sha256").hexdigest()


def filter_links(base_url, form, preferences):
    query = QueryDict(mutable=True)
    selected_game = form.cleaned_data.get("game")
    for key, value in form.cleaned_data.items():
        if value and not (key == "sort" and value == "newest"):
            query[key] = value.pk if key == "game" else value
    chips = []
    filter_keys = [key for key in query if key != "sort"]
    query.update(preferences)
    for key in filter_keys:
        value = query[key]
        rest = query.copy()
        rest.pop(key)
        field = form.fields[key]
        if key == "game":
            label = selected_game.title
        elif isinstance(field, forms.ChoiceField):
            label = {str(code): name for code, name in field.choices}.get(value, value)
        else:
            label = value
        chips.append((field.label, label, base_url + ("?" + rest.urlencode() if rest else "")))
    if preferences:
        rest = query.copy()
        for key in preferences:
            rest.pop(key)
        chips.append(("Playstyle Fit", "My preferences", base_url + ("?" + rest.urlencode() if rest else "")))
    return query, chips


def fit_parameters(request):
    token = request.GET.get("fit")
    if not token:
        # Older demo links still carry explicit, validated answers.
        form = FitPreferences(request.GET)
        return form, form.parameters()
    answers = read_answers(request, token)
    form = FitPreferences(answers or {})
    if answers is None or not form.is_valid():
        form.add_error(None, "This comparison has expired. Choose your preferences again.")
        return form, {}
    return form, {"fit": token}


@protected
@require_POST
def compare(request, *, demo, mine=False, team_id=None):
    form = FitPreferences(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("Check the selected preferences and try again.")
    if team_id:
        get_object_or_404(visible_listings(demo), pk=team_id)
        destination = reverse("teammates:detail", args=[team_id])
        keys = ("game",)
    else:
        destination = reverse("teammates:my_games" if mine else "teammates:discover")
        keys = DiscoveryFilters.base_fields
    params = QueryDict(mutable=True)
    for key in keys:
        value = request.POST.get(key, "").strip()
        if value and not (key == "sort" and value == "newest"):
            params[key] = value
    answers = form.parameters()
    if answers:
        params["fit"] = remember_answers(request, answers)
    if params:
        destination += "?" + params.urlencode()
    return redirect(destination + ("#team-fit" if team_id else ""))


@protected
@require_safe
def discover(request, *, demo, mine=False):
    listings = visible_listings(demo)
    form = DiscoveryFilters(request.GET, listings)
    valid_filters = form.is_valid()
    games = library_game_map(request.user, listings) if mine else None
    selected_game = form.cleaned_data.get("game")
    game_ids = None
    invalid_scope = "game" in form.errors or "community" in form.errors
    if invalid_scope:
        listings = listings.none()
    elif selected_game:
        game_ids = related_game_ids(selected_game)
        listings = listings.filter(game_id__in=game_ids)
    results = discovery_results(listings, form.cleaned_data, games)
    page = Paginator(with_cards(results), PAGE_SIZE).get_page(request.GET.get("page", "1")[:10])
    cards = [card_data(team, games[team.game_id] if mine else None) for team in page]
    fit_form, preferences = fit_parameters(request)
    if preferences:
        for card in cards:
            card["fit"] = playstyle_fit(card, fit_form.cleaned_data, game_ids)
    groups = [(game, list(group)) for game, group in groupby(cards, key=lambda card: card["game"])] if mine else []
    base_url = reverse("teammates:my_games" if mine else "teammates:discover")
    query, chips = filter_links(base_url, form, preferences)
    detail_params = QueryDict(mutable=True)
    detail_params.update(preferences)
    if selected_game:
        detail_params["game"] = selected_game.pk
    suggested_roles = configured_positions().filter(team__in=results, occupied=False).values("role").annotate(
        total=Count("pk"),
    ).order_by("-total", "role").values_list("role", flat=True)[:4]

    def page_url(number):
        params = query.copy()
        params["page"] = number
        return base_url + "?" + params.urlencode()

    context = {
        "navigation_scope": navigation_scope(request),
        "form": form, "invalid_filters": not valid_filters, "mine": mine, "base_url": base_url,
        "fit_form": fit_form, "fit_active": bool(preferences), "detail_params": detail_params.urlencode(),
        "selected_game": selected_game, "invalid_scope": invalid_scope, "has_library_games": bool(games),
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
def related_cards(request, object_id, *, demo, scope):
    listings = visible_listings(demo)
    if scope == "game":
        game = get_object_or_404(Game, pk=object_id)
        listings = listings.filter(game_id__in=related_game_ids(game))
    else:
        community = get_object_or_404(Community.objects.filter(is_active=True), pk=object_id)
        listings = listings.filter(community=community)
    rows = with_cards(listings.order_by("-created_at", "-pk")[:3])
    return render(request, "games/teammates/_related_cards.html", {"related_cards": [card_data(team) for team in rows]})


@protected
@require_safe
def detail(request, team_id, *, demo):
    team = owner_listing(request.user, team_id)
    if team is None:
        team = get_object_or_404(with_cards(visible_listings(demo)), pk=team_id)
    card = card_data(team)
    owner = team.owner_id == request.user.pk
    context = {"card": card, "owner": owner, "status_text": listing_status(team),
               "navigation_scope": navigation_scope(request)}
    if owner:
        waiting = waiting_requests(active_demo_ids(demo)).filter(team=team).order_by("created_at", "pk")
        page = Paginator(waiting, PAGE_SIZE).get_page(request.GET.get("requests_page", "1")[:10])
        open_role_ids = {group["role"] for group in card["open_roles"]}
        context.update(
            actions=listing_actions(team, card["available"]), waiting_page=page,
            requests_open=card["accepting"],
            waiting_rows=[(entry, demo.accounts[entry.user_id].label, entry.requested_role in open_role_ids) for entry in page],
        )
    else:
        latest = team.participations.filter(user=request.user).order_by("-created_at", "-pk").first()
        scope = GameScope(request.GET)
        fit_form, preferences = fit_parameters(request)
        selected_game = scope.cleaned_data["game"] if scope.is_valid() else None
        if not scope.errors and not fit_form.errors and (preferences or selected_game):
            card["fit"] = playstyle_fit(card, fit_form.cleaned_data, related_game_ids(selected_game) if selected_game else None)
        context.update(
            report_form=TeamReportForm(initial={"revision": team.updated_at.isoformat()}),
            reported=TeamReport.objects.filter(team=team, reporter=request.user, listing_revision=team.updated_at).exists(),
            fit_form=fit_form, fit_active=bool(preferences), selected_game=selected_game, invalid_scope=bool(scope.errors),
            role_categories=RoleCategory.choices, role_definitions=ROLES,
            suggested_roles=[(group["role"], group["name"]) for group in card["open_roles"][:4]],
            participation=participation_row(latest, card) if latest else None,
            can_request=bool(card["open_roles"] and (latest is None or latest.status not in ACTIVE_PARTICIPATION)),
            submission_id=uuid4(),
        )
    return render(request, "games/teammates/detail.html", context)


@protected
@require_POST
def report(request, team_id, *, demo):
    form = TeamReportForm(request.POST)
    details = reverse("teammates:detail", args=[team_id])
    if not form.is_valid():
        return participation_feedback(request, "Choose a reason on the current listing and try again.",
                                      status=400, return_url=details, return_label="Review listing")
    try:
        created = report_listing(request.user, team_id, **form.cleaned_data)
    except StaleSubmission as error:
        return participation_feedback(request, str(error), status=409, return_url=details, return_label="Review listing")
    if created:
        messages.success(request, "Your report was sent for review.")
    else:
        messages.info(request, "You already reported this version of the listing.")
    return redirect(details)


def owner_listing(user, team_id):
    return with_cards(TeamListing.objects.filter(pk=team_id, owner=user)).first()


LISTING_TABS = {
    "all": ("All listings", {}),
    "open": ("Open", {"lifecycle": ListingState.OPEN, "moderation_status": Moderation.APPROVED}),
    "review": ("Under review", {"moderation_status": Moderation.PENDING}),
    "rejected": ("Needs changes", {"moderation_status": Moderation.REJECTED}),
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
    if practice_team(team):
        return "Private practice team"
    return {Moderation.PENDING: "Under review", Moderation.REJECTED: "Needs changes", Moderation.APPROVED: "Open"}[
        team.moderation_status
    ]


def listing_actions(team, available):
    if team.lifecycle == ListingState.ARCHIVED:
        return []
    actions = ["archive"]
    if team.lifecycle == ListingState.OPEN:
        actions.insert(0, "close")
    elif team.moderation_status == Moderation.APPROVED and available and (team.community_id is None or team.community.is_active):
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
        listings = moderated_listings(listings)
    if scope in ("review", "rejected"):
        listings = listings.exclude(lifecycle=ListingState.ARCHIVED)
    listings = listings.annotate(waiting_count=Count("participations", filter=Q(
        participations__status=ParticipationState.PENDING, participations__user_id__in=active_demo_ids(demo),
    )))
    page = Paginator(with_cards(listings.order_by("-updated_at", "-pk")), PAGE_SIZE).get_page(request.GET.get("page", "1")[:10])
    cards = [(card_data(team), listing_status(team)) for team in page]
    return render(request, "games/teammates/my_listings.html", {
        "scope": scope, "tabs": [(key, title) for key, (title, _) in LISTING_TABS.items()], "cards": cards, "page": page,
    })


@protected
@require_safe
def editor_games(request, *, demo):
    games = catalog_picker(request.GET.get("q", "").strip()[:200])
    return JsonResponse({"games": [game.pk for game in games]})


@protected
@require_safe
def game_preview(request, game_id, *, demo):
    from .services.game_details import game_overview

    game = get_object_or_404(eligible_games(), pk=game_id)
    return render(request, "games/_game_overview.html", {
        **game_overview(game), "editor_preview": True, "navigation_scope": navigation_scope(request),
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
                if practice_team(result):
                    messages.success(request, "Private practice team saved." if team else "Private practice team created.")
                elif team and result.updated_at == team.updated_at:
                    messages.info(request, "Your listing already has those details.")
                else:
                    messages.success(request, "Your listing was sent for review.")
                return redirect("teammates:detail", team_id=result.pk)
    practice = practice_team(team)
    profiles = builder_catalog(form.games, practice=practice)
    # On a rejected POST the rendered form contains the submitted values, not the saved setup.
    saved_setup = None
    if form.is_bound:
        saved_setup = {
            "fields": {name: str(initial.get(name) or "") for name in ListingDraft.__dataclass_fields__},
            "positions": [[role, str(count)] for role, count in counts.items()],
        }
    return render(request, "games/teammates/editor.html", {
        "navigation_scope": navigation_scope(request),
        "saved_setup": saved_setup, "practice": practice,
        "form": form, "positions": positions, "team": team, "game_locked": game_locked,
        "games": {pk: {**profiles[pk], "title": game.title, "cover": asset_path(game.background_image),
                       "year": game.release_year or "", "details": reverse("teammates:game_preview", args=[pk]),
                       "genre": "" if game.genre in {"Unknown", "Steam Game"} else game.genre}
                  for pk, game in form.games.items()},
        "roles": ROLES, "role_categories": RoleCategory.choices,
        "builder": {"templates": builder_templates(practice=practice),
                    "goal_templates": PRACTICE_GOALS if practice else {},
                    "style_templates": PRACTICE_STYLES if practice else {},
                    "occupied": Counter(slot.role for slot in team.team_positions if slot.occupied) if team else {}},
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


PARTICIPATION_TABS = {
    "all": "All activity", "pending": "Waiting for a reply", "active": "On a team", "history": "Past activity",
}
PARTICIPATION_ACTIONS = {
    "accept": (ParticipationState.ACCEPTED, "The request was accepted and the place is confirmed."),
    "reject": (ParticipationState.REJECTED, "The request was declined."),
    "withdraw": (ParticipationState.CANCELLED, "Your request is no longer waiting."),
    "leave": (ParticipationState.LEFT, "You left the team and released your place."),
}


@protected
@require_safe
def my_teams(request, *, demo):
    scope = request.GET.get("status", "all")
    if scope not in PARTICIPATION_TABS:
        scope = "all"
    activity = TeamParticipation.objects.filter(user=request.user)
    if scope == "active":
        activity = activity.filter(status=ParticipationState.ACCEPTED)
    elif scope == "pending":
        activity = activity.filter(status=ParticipationState.PENDING)
    elif scope == "history":
        activity = activity.exclude(status__in=ACTIVE_PARTICIPATION)
    activity = activity.prefetch_related(Prefetch(
        "team", queryset=with_cards(visible_listings(demo)), to_attr="visible_team",
    )).order_by("-updated_at", "-pk")
    page = Paginator(activity, PAGE_SIZE).get_page(request.GET.get("page", "1")[:10])
    return render(request, "games/teammates/my_teams.html", {
        "practice_teams": practice_cards(request.user) if scope == "all" else (),
        "show_practice_empty": scope == "all" and practice_team(None),
        "scope": scope, "tabs": PARTICIPATION_TABS.items(), "page": page,
        "rows": [participation_row(entry, card_data(entry.visible_team) if entry.visible_team else None) for entry in page],
    })


def participation_feedback(request, message, *, status, return_url, return_label):
    return render(request, "games/teammates/participation_feedback.html", {
        "message": message, "return_url": return_url, "return_label": return_label,
    }, status=status)


@protected
@require_POST
def request_role(request, team_id, *, demo):
    form = ParticipationRequestForm(request.POST)
    details = reverse("teammates:detail", args=[team_id])
    if not form.is_valid():
        return participation_feedback(request, "Choose an available role from the latest listing and try again.",
                                      status=400, return_url=details, return_label="Check team details")
    try:
        entry = submit_request(request.user, team_id, **form.cleaned_data)
    except Http404:
        return participation_feedback(request, "This listing is no longer available for requests.", status=404,
                                      return_url=reverse("teammates:discover"), return_label="Browse open teams")
    except (InvalidInput, StaleSubmission) as error:
        return participation_feedback(request, str(error), status=409 if isinstance(error, StaleSubmission) else 400,
                                      return_url=details, return_label="Check team details")
    if entry.status == ParticipationState.PENDING:
        messages.success(request, "Your request is waiting for the organizer's reply.")
    else:
        messages.info(request, "This request already has a result. Its current status is in My Teams.")
    return redirect("teammates:my_teams")


@protected
@require_POST
def participation_action(request, team_id, participation_id, action, *, demo):
    if action not in PARTICIPATION_ACTIONS:
        raise Http404
    status, success = PARTICIPATION_ACTIONS[action]
    organizer = action in {"accept", "reject"}
    if organizer:
        return_url = reverse("teammates:detail", args=[team_id]) + "#team-requests"
        return_label = "Refresh team requests"
    else:
        return_url, return_label = reverse("teammates:my_teams"), "Return to My Teams"
    try:
        change_participation(request.user, team_id, participation_id, status)
    except (InvalidInput, StaleSubmission) as error:
        return participation_feedback(request, str(error), status=409 if isinstance(error, StaleSubmission) else 400,
                                      return_url=return_url, return_label=return_label)
    messages.success(request, success)
    return redirect(return_url)
