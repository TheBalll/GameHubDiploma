"""Resolve game communities without mixing the local and synthetic databases."""

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.urls import reverse

from games.community_models import Community
from . import community_access
from .community_catalog import canonical_games, eligible_games


STEAM_GROUP_SALT = "gamehub.group.steam.v1"
GROUP_SALT = "gamehub.group.igdb.v1"


@transaction.atomic
def seed_game_communities(demo):
    if (not demo or demo is not getattr(settings, "COMMUNITY_DEMO", None)
            or not community_access.verified_demo_database(demo)):
        raise ValueError("Expected an isolated community database.")
    games = canonical_games(eligible_games().order_by("pk"))
    existing = dict(Community.objects.values_list("slug", "game_id"))
    assigned = set(existing.values())
    rows = []
    for game, igdb_id in games.values():
        if game.pk in assigned or not game.title.strip():
            continue
        base = f"game-igdb-{igdb_id}" if igdb_id else f"game-local-{game.pk}"
        slug = base
        suffix = 1
        while slug in existing:
            suffix += 1
            slug = f"{base}-{suffix}"
        existing[slug] = game.pk
        assigned.add(game.pk)
        rows.append(Community(
            game=game, slug=slug, name=game.title.strip()[:120],
            description=f"Share strategies, ask questions and discuss {game.title.strip()}.",
        ))
    Community.objects.bulk_create(rows)


def game_community_url(request, game):
    """A normal account may pass a public IGDB key, never its local game ID."""
    demo = community_access.demo_viewer(request)
    local = community_access.local_game_access(request)
    if not local and not demo and not community_access.presentation_allowed(request):
        return None
    match = canonical_games(eligible_games().filter(pk=game.pk)).get(game.pk)
    if not match:
        return None
    canonical, igdb_id = match
    if local:
        return reverse("game_group", args=[canonical.pk]) if canonical.title.strip() else None
    if demo:
        slug = Community.objects.filter(game=canonical, is_active=True).values_list("slug", flat=True).first()
        return reverse("community:detail", args=[slug]) if slug else None
    if not igdb_id:
        return None
    path = reverse("community:by_game", args=[igdb_id]).lstrip("/")
    return reverse("presentation_continue", args=[path])


def external_group_url(request, game_id, title, *, steam=False):
    """Sign per-account links after reading the shared search cache."""
    if not community_access.local_game_access(request):
        return None
    salt = STEAM_GROUP_SALT if steam else GROUP_SALT
    ticket = signing.dumps([request.user.pk, game_id, title], salt=salt)
    return reverse("steam_group" if steam else "external_group", args=[game_id], query={"ticket": ticket})


def steam_community_url(request, entry, product):
    from .steam_products import non_game_product_type

    if non_game_product_type(product):
        return None
    return external_group_url(request, entry.steam_app_id, entry.name, steam=True)
