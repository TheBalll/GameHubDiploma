"""In-process provider responses for the verified presentation database only."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.utils import timezone

from games.models import Game, SteamAccount
from games.steam_service import SteamSyncError
from .community_access import verified_demo_database
from .complete_demo_data import STEAM_UNAVAILABLE
from .recommendation_ranking import rank_local_recommendations
from .teammate_demo_art import game_cover
from .upcoming_catalog import CatalogChanged, CatalogRead, CatalogSnapshot
from .upcoming_games import (
    EXACT_FORMAT, FULL_RELEASE, TBD_FORMAT, IgdbLookups, UpcomingCatalog,
    _announced_game, _normalize_game, add_calendar_months,
)


# Offset in days from demo startup. None is an explicitly undated announcement.
RELEASES = (
    ("Cloudline Express", "Simulation", 5, "Route an electric train above a sea of clouds."),
    ("Sunken Compass", "Adventure", 12, "Recover a compass from a city beneath the waves."),
    ("Alpine Circuit", "Racing", 18, "Master the winding passes of an alpine rally."),
    ("Orchard Atlas", "Puzzle", 27, "Fit the missing valleys into a hand-painted map."),
    ("Foundry Frontier", "Strategy", 36, "Connect remote factories without exhausting the valley."),
    ("Wildlight", "Survival", 58, "Keep a forest sanctuary glowing through a long winter."),
    ("Towers of Rain", "RPG", 84, "Explore cloud towers with a party of weather mages."),
    ("Lighthouse Guild", "Co-op", 120, "Restore a chain of island beacons together."),
    ("Parallel Gardens", "Sandbox", 175, "Build matching skylines in two mirrored worlds."),
    ("Afterglow Cup", "Sports", 231, "Take a small team to the summer finals."),
    ("Lantern Parade", "Rhythm", 305, "Direct a festival to a changing tempo."),
    ("Polaris Transit", "Simulation", 390, "Plan transport across a polar archipelago."),
    ("Paper Kingdoms", "Strategy", 480, "Balance resources in a folding world."),
    ("Midnight Glacier", "Adventure", 570, "Chart a glacier under the northern lights."),
    ("Aster Vale", "RPG", None, "Bring colour back to the valley of sleeping stars."),
    ("Echo Boulevard", "Racing", None, "Race through a city built from sound."),
    ("Riverglass", "Puzzle", None, "Redirect light through a maze of glass canals."),
    ("Skyforge Trails", "Adventure", None, "Explore a countryside of floating workshops."),
    ("Tidal Gardens", "Sandbox", None, "Create an island that changes with the tide."),
    ("Windward Guild", "Co-op", None, "Share a flying workshop with a team of inventors."),
)


def release_snapshots(demo, port):
    # Synthetic reference IDs are internal to these fixture responses.
    lookups = IgdbLookups({1: EXACT_FORMAT, 2: TBD_FORMAT}, {1: "worldwide"},
                          {1: FULL_RELEASE}, {1: "Main Game"}, {})
    now = timezone.now().astimezone(UTC)
    today = now.date()
    soon, later, announced, scores = [], [], [], {}
    records = []
    for index, (title, genre, days, description) in enumerate(RELEASES, 1):
        pk = 1000 + index
        day = today + timedelta(days=days) if days else None
        release = {"release_region": 1, "date_format": 1 if day else 2, "status": 1}
        if day:
            release["date"] = int(datetime.combine(day, time(), tzinfo=UTC).timestamp())
        platforms = [{"id": 1, "name": "PC"}]
        if index % 2:
            platforms.append({"id": 2, "name": "Console"})
        row = {
            "id": pk, "name": title, "genres": [{"name": genre}], "game_type": 1,
            "websites": [{"type": {"type": "Official"}, "trusted": True, "url": "https://studio.example/"}],
            "release_dates": [dict(release, platform=platform) for platform in platforms],
        }
        if day:
            card = _normalize_game(row, lookups, today, add_calendar_months(today, 24))
            target = soon if day <= add_calendar_months(today, 12) else later
            scores[pk] = (index * 37) % 100
        else:
            card = _announced_game(row, lookups, frozenset())
            target = announced
        if not card:
            raise ValueError("Invalid fictional release fixture.")
        cover = game_cover(demo.assets, f"release-{index}", title, genre, pk)
        target.append(replace(card, cover_url=cover))
        records.append(Game(title=title, genre=genre, developer="GameHub Demo Studio", igdb_id=pk,
                            description=description, release_year=day.year if day else 0,
                            background_image=f"http://127.0.0.1:{port}{cover}"))
    Game.objects.bulk_create(records)
    return {
        False: CatalogSnapshot(UpcomingCatalog(today, tuple(soon), tuple(later), ()), uuid4().hex, now, scores),
        True: CatalogSnapshot(UpcomingCatalog(today, (), (), (), announced=tuple(announced)), uuid4().hex, now, {}),
    }


@contextmanager
def offline_providers(demo, port, responses):
    if not (settings.DEBUG and demo.complete and settings.COMMUNITY_DEMO is demo and verified_demo_database(demo)):
        raise ValueError("Offline providers require the verified presentation database.")
    snapshots = release_snapshots(demo, port)

    def releases(*, version=None, announced=False):
        now = timezone.now().astimezone(UTC)
        current = CatalogRead(snapshots[announced], now.date(), now)
        if version and version != current.version:
            raise CatalogChanged
        return current

    def owned(identity):
        if identity == STEAM_UNAVAILABLE:
            raise SteamSyncError(SteamAccount.SyncResult.UNAVAILABLE)
        if identity not in responses:
            raise SteamSyncError(SteamAccount.SyncResult.INVALID)
        return responses[identity]

    def already_enriched(user_id, account_id):
        # The same games and metadata are already present in the temporary catalog.
        return "skipped", False

    with (
        patch("games.services.steam_sync.get_owned_games", owned),
        patch("games.steam_views.enrich_synced_library", already_enriched),
        patch("games.recommendation_views.rank_recommendations", rank_local_recommendations),
        patch("games.upcoming_views.get_cached_catalog", releases),
    ):
        yield
