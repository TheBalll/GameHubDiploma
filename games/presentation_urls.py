"""URL configuration used exclusively inside a synthetic presentation process."""

from django.contrib.auth.models import User
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import include, path
from django.views.decorators.http import require_GET

from .community_views import protected
from .models import FriendRequest, Game
from games.services.game_communities import game_community_url
from .services.game_details import game_overview, similar_catalog_games
from .services.community_discussions import related_discussions
from .services.teammate_discovery import practice_cards
from .services.compatibility_access import demo_pair, sharing_state


@protected
@require_GET
def players(request, user_id=None):
    viewer = request.user.pk
    friendships = FriendRequest.objects.filter(
        Q(sender_id=viewer) | Q(receiver_id=viewer), status=FriendRequest.Status.ACCEPTED,
    )
    pairs = {f.receiver_id if f.sender_id == viewer else f.sender_id: f for f in friendships}
    people = User.objects.select_related("profile").in_bulk([viewer, *pairs])
    rows = []
    for pk, person in people.items():
        if user_id and user_id != pk:
            continue
        if pk != viewer and not demo_pair(request, pk):
            continue
        allowed = pk != viewer and sharing_state(pairs[pk], viewer)["allowed"]
        rows.append((person, allowed))
    if not rows:
        raise Http404
    return render(request, "games/presentation/players.html", {"players": rows})


@protected
@require_GET
def game(request, game_id):
    game = get_object_or_404(Game, pk=game_id)
    overview = game_overview(game)
    return render(request, "games/game_detail.html", {
        **overview,
        "similar": similar_catalog_games(game, overview["facts"]),
        "practice_teams": practice_cards(request.user, game=game),
        "game_community_url": game_community_url(request, game),
        "related_discussions": related_discussions(game),
    })


urlpatterns = [
    path("friends/", players, name="presentation_players"),
    path("users/<int:user_id>/", players, name="public_profile"),
    path("games/<int:game_id>/", game, name="game_detail"),
    path("", include("config.urls")),
]
