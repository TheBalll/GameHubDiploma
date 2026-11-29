from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from math import ceil
from threading import Lock
from uuid import uuid4

from django.core.cache import cache
from django.utils import timezone
from requests import RequestException

from .metadata_enrichment import _retry_after_seconds
from .upcoming_games import (
    EXACT_FORMAT,
    LATER_GAME_LIMIT,
    NEAR_GAME_LIMIT,
    UpcomingCatalog,
    UpcomingGame,
    add_calendar_months,
    fetch_upcoming_games,
    load_igdb_lookups,
)


CATALOG_KEY = "upcoming:v1:catalog"
LOOKUPS_KEY = "upcoming:v1:lookups"
RETRY_KEY = "upcoming:v1:retry"
FRESH_SECONDS = 60 * 60
STALE_SECONDS = 24 * 60 * 60
LOOKUP_SECONDS = 7 * STALE_SECONDS
ERROR_RETRY_SECONDS = 60

PAGE_SIZE = 24
PREVIEW_SIZE = 4
MAX_PAGE = ceil(NEAR_GAME_LIMIT / PAGE_SIZE)
PERIODS = (
    ("next_30_days", "Next 30 Days"),
    ("next_3_months", "Next 3 Months"),
    ("next_6_months", "Next 6 Months"),
    ("next_12_months", "Next 12 Months"),
    ("later", "Later"),
)
SORTS = (
    ("date_asc", "Release Date: Earliest First"),
    ("date_desc", "Release Date: Latest First"),
    ("title_asc", "Title: A–Z"),
    ("title_desc", "Title: Z–A"),
)

_refresh_lock = Lock()


class CatalogChanged(Exception):
    pass


class CatalogUnavailable(Exception):
    def __init__(self, retry_after):
        self.retry_after = retry_after


@dataclass(frozen=True)
class CatalogSnapshot:
    catalog: UpcomingCatalog
    identifier: str
    fetched_at: datetime


@dataclass(frozen=True)
class CatalogRead:
    snapshot: CatalogSnapshot
    today: date
    freshness: str

    @property
    def version(self):
        return f"{self.snapshot.identifier}.{self.today.isoformat()}"


@dataclass(frozen=True)
class CatalogSelection:
    items: tuple[UpcomingGame, ...]
    filters: dict
    limited_sources: tuple[str, ...]


def _read_snapshot(now):
    snapshot = cache.get(CATALOG_KEY)
    if snapshot is None:
        return None
    age = (now - snapshot.fetched_at).total_seconds()
    if age >= STALE_SECONDS:
        return None
    freshness = "fresh" if age < FRESH_SECONDS else "stale"
    return CatalogRead(snapshot, now.date(), freshness)


def _retry_remaining(now):
    retry_at = cache.get(RETRY_KEY)
    return max(0, ceil(retry_at - now.timestamp())) if retry_at is not None else 0


def _stale_or_unavailable(current, retry_after):
    if current is None:
        raise CatalogUnavailable(retry_after)
    return current


def _refresh_catalog(now):
    try:
        lookups = cache.get(LOOKUPS_KEY)
        if lookups is None:
            lookups = load_igdb_lookups()
            cache.set(LOOKUPS_KEY, lookups, timeout=LOOKUP_SECONDS)
        catalog = fetch_upcoming_games(lookups, today=now.date())
        if not catalog.complete:
            raise ValueError("Incomplete IGDB catalog.")
    except (RequestException, ValueError, TypeError, KeyError) as error:
        failed_at = timezone.now().astimezone(UTC)
        response = error.response if isinstance(error, RequestException) else None
        delay = ERROR_RETRY_SECONDS
        if response is not None and response.status_code == 429:
            delay = max(1, _retry_after_seconds(response.headers.get("Retry-After"), failed_at))
        # Keep an unrepresentably long upstream deadline from overflowing the cache timeout.
        delay = min(delay, int((datetime.max.replace(tzinfo=UTC) - failed_at).total_seconds()) - 1)
        cache.set(RETRY_KEY, failed_at.timestamp() + delay, timeout=delay)
        return _stale_or_unavailable(_read_snapshot(failed_at), delay)

    fetched_at = timezone.now().astimezone(UTC)
    snapshot = CatalogSnapshot(catalog, uuid4().hex, fetched_at)
    cache.set(CATALOG_KEY, snapshot, timeout=STALE_SECONDS)
    cache.delete(RETRY_KEY)
    return CatalogRead(snapshot, fetched_at.date(), "fresh")


def get_cached_catalog(*, version=None):
    """Read the shared catalog. A pinned read never refreshes it."""
    now = timezone.now().astimezone(UTC)
    current = _read_snapshot(now)
    if version is not None:
        if current is None or version != current.version:
            raise CatalogChanged
        return current
    if current is not None and current.freshness == "fresh":
        return current
    if not _refresh_lock.acquire(blocking=False):
        return _stale_or_unavailable(current, 1)
    try:
        now = timezone.now().astimezone(UTC)
        current = _read_snapshot(now)
        if current is not None and current.freshness == "fresh":
            return current
        retry_after = _retry_remaining(now)
        if retry_after:
            return _stale_or_unavailable(current, retry_after)
        return _refresh_catalog(now)
    finally:
        _refresh_lock.release()


def _period_bounds(period, today):
    if period == "later":
        return add_calendar_months(today, 12) + timedelta(days=1), add_calendar_months(today, 24)
    if period == "next_30_days":
        return today, today + timedelta(days=30)
    months = {"next_3_months": 3, "next_6_months": 6, "next_12_months": 12}
    return today, add_calendar_months(today, months[period])


def _current_release(release, today, horizon):
    window = release.window
    if window.start is None or window.start > horizon or window.end < today:
        return None
    if window.precision == EXACT_FORMAT and window.start <= today:
        return None
    if release.countdown_days is not None:
        return replace(release, countdown_days=(window.start - today).days)
    return release


def select_catalog(read, *, q="", genre="", platform=None, period="next_12_months", sort="date_asc", igdb_id=None):
    """Filter the release records before choosing the card's displayed date."""
    today = read.today
    start, end = _period_bounds(period, today)
    horizon = add_calendar_months(today, 24)
    catalog = read.snapshot.catalog
    genres = set()
    platforms = {}
    matches = []
    for game in (*catalog.next_12_months, *catalog.later):
        available = tuple(
            current for release in game.releases
            if (current := _current_release(release, today, horizon)) is not None
        )
        if not available:
            continue
        genres.update(game.genres)
        for release in available:
            platforms.setdefault(release.platform.id, release.platform.name)
        if igdb_id is not None and game.igdb_id != igdb_id:
            continue
        if q.casefold() not in game.title.casefold() or (genre and genre.casefold() not in {
            name.casefold() for name in game.genres
        }):
            continue
        releases = tuple(
            release for release in available
            if (platform is None or release.platform.id == platform)
            and release.window.start <= end and release.window.end >= start
        )
        if releases:
            matches.append(replace(game, releases=releases))

    # Preserve ID order for identical titles, and title order for date ties.
    matches.sort(key=lambda game: game.igdb_id)
    matches.sort(key=lambda game: game.title.casefold(), reverse=sort == "title_desc")
    if sort.startswith("date_"):
        matches.sort(
            key=lambda game: max(today, game.primary_release.window.start), reverse=sort == "date_desc",
        )
    limit = LATER_GAME_LIMIT if period == "later" else NEAR_GAME_LIMIT
    limited = catalog.limited_sources
    if len(matches) > limit:
        source = "later" if period == "later" else "next_12_months"
        limited = tuple(dict.fromkeys((*limited, source)))
    filters = {
        "genres": sorted(genres, key=lambda name: (name.casefold(), name)),
        "platforms": [
            {"id": pk, "name": name}
            for pk, name in sorted(platforms.items(), key=lambda item: (item[1].casefold(), item[0]))
        ],
        "periods": [{"value": value, "label": label} for value, label in PERIODS],
        "sorts": [{"value": value, "label": label} for value, label in SORTS],
    }
    return CatalogSelection(tuple(matches[:limit]), filters, limited)
