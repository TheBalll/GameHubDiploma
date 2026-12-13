"""Recent activity from dated records still present in the owner's account."""

from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import F, Value
from django.utils import timezone

from games.models import Game, LibraryEntry, Review, SteamAccount

from .community_catalog import canonical_games


ACTIVITY_PAGE_SIZE = 5


def recent_activity(user, page_number=1):
    """Keep distinct actions on the same game and resolve links for this page only."""
    if not user.is_authenticated or not user.is_active or user.pk is None:
        raise PermissionDenied

    now = timezone.now()
    additions = LibraryEntry.objects.filter(user=user, added_at__lte=now).values(
        "id", "game_id", kind=Value("library"), occurred_at=F("added_at"),
    )
    reviews = Review.objects.filter(user=user, created_at__lte=now).values(
        "id", "game_id", kind=Value("review"), occurred_at=F("created_at"),
    )
    connections = SteamAccount.objects.filter(user=user, connected_at__lte=now).values(
        "id", game_id=Value(None, output_field=Game._meta.pk),
        kind=Value("steam_connected"), occurred_at=F("connected_at"),
    )
    events = additions.union(reviews, connections, all=True).order_by("-occurred_at", "kind", "-id")
    page = Paginator(events, ACTIVITY_PAGE_SIZE).get_page(page_number)
    game_ids = {row["game_id"] for row in page.object_list if row["game_id"] is not None}
    games = Game.objects.only("title", "steam_id", "igdb_id").in_bulk(game_ids)
    canonical = canonical_games(games.values())

    items = []
    for row in page.object_list:
        game_id = row["game_id"]
        game = games.get(game_id)
        if game_id is not None and game is None:
            continue  # The game was removed between the event and game queries.
        if game_id in canonical:
            game = canonical[game_id][0]
        items.append({
            "kind": row["kind"], "occurred_at": row["occurred_at"],
            "game_id": game.pk if game else None, "title": game.title if game else None,
        })
    page.object_list = items
    return page
