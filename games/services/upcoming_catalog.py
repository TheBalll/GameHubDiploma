from calendar import month_name, monthrange
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from math import ceil
from threading import Lock
from uuid import uuid4

from django.core.cache import cache
from django.utils import timezone
from requests import RequestException

from .retry_after import provider_retry_seconds
from .upcoming_games import (
    EXACT_FORMAT,
    LATER_GAME_LIMIT,
    NEAR_GAME_LIMIT,
    UpcomingCatalog,
    UpcomingGame,
    add_calendar_months,
    fetch_announced_games,
    fetch_upcoming_games,
    load_igdb_lookups,
)
from .upcoming_popscore import fetch_steam_popularity, load_steam_popularity_type


CATALOG_KEY = "upcoming:v3:catalog"
ANNOUNCED_KEY = "upcoming:v3:announced"
ANNOUNCED_RETRY_KEY = "upcoming:v3:announced:retry"
LOOKUPS_KEY = "upcoming:v3:lookups"
RETRY_KEY = "upcoming:v3:retry"
POPSCORE_KEY = "upcoming:v3:popularity"
POPSCORE_TYPE_KEY = "upcoming:v3:popularity:type"
POPSCORE_RETRY_KEY = "upcoming:v3:popularity:retry"
FRESH_SECONDS = 60 * 60
STALE_SECONDS = 24 * 60 * 60
LOOKUP_SECONDS = 7 * STALE_SECONDS
ERROR_RETRY_SECONDS = 60
POPULARITY_FRESH_SECONDS = STALE_SECONDS
POPULARITY_STALE_SECONDS = 3 * POPULARITY_FRESH_SECONDS
POPULARITY_RETRY_SECONDS = 15 * 60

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
    ("most_anticipated", "Most Anticipated"),
)
ANNOUNCED_SORTS = tuple(item for item in SORTS if item[0].startswith("title_"))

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
    scores: dict[int, float]


@dataclass(frozen=True)
class PopularitySnapshot:
    scores: dict[int, float]
    fetched_at: datetime


@dataclass(frozen=True)
class CatalogRead:
    snapshot: CatalogSnapshot
    today: date
    now: datetime

    @property
    def version(self):
        return f"{self.snapshot.identifier}.{self.today.isoformat()}"

    @property
    def freshness(self):
        return "stale" if (self.now - self.snapshot.fetched_at).total_seconds() >= FRESH_SECONDS else "fresh"

@dataclass(frozen=True)
class CatalogSelection:
    items: tuple[UpcomingGame, ...]
    filters: dict
    limited_sources: tuple[str, ...]


def _read_snapshot(now, key=CATALOG_KEY):
    snapshot = cache.get(key)
    if snapshot is None or (now - snapshot.fetched_at).total_seconds() >= STALE_SECONDS:
        return None
    return CatalogRead(snapshot, now.date(), now)


def _retry_remaining(now, key):
    retry_at = cache.get(key)
    return max(0, ceil(retry_at - now.timestamp())) if retry_at is not None else 0


def _stale_or_unavailable(current, retry_after):
    if current is None:
        raise CatalogUnavailable(retry_after)
    return current


def _back_off(key, error, delay):
    failed_at = timezone.now().astimezone(UTC)
    if delay_from_provider := provider_retry_seconds(error, failed_at):
        delay = delay_from_provider
    cache.set(key, failed_at.timestamp() + delay, timeout=delay)


def _refresh_popularity():
    try:
        type_id = cache.get(POPSCORE_TYPE_KEY)
        if type_id is None:
            type_id = load_steam_popularity_type()
            cache.set(POPSCORE_TYPE_KEY, type_id, timeout=LOOKUP_SECONDS)
        scores = fetch_steam_popularity(type_id)
    except (RequestException, ValueError, TypeError, KeyError) as error:
        _back_off(POPSCORE_RETRY_KEY, error, POPULARITY_RETRY_SECONDS)
        return cache.get(POPSCORE_KEY)
    snapshot = PopularitySnapshot(scores, timezone.now().astimezone(UTC))
    cache.set(POPSCORE_KEY, snapshot, timeout=POPULARITY_STALE_SECONDS)
    cache.delete(POPSCORE_RETRY_KEY)
    return snapshot


def _publish(catalog, scores, fetched_at, now, key=CATALOG_KEY):
    snapshot = CatalogSnapshot(catalog, uuid4().hex, fetched_at, scores)
    cache.set(key, snapshot, timeout=STALE_SECONDS - (now - fetched_at).total_seconds())
    return CatalogRead(snapshot, now.date(), now)


def _refresh_dates(today, scores, *, announced=False):
    retry_key = ANNOUNCED_RETRY_KEY if announced else RETRY_KEY
    try:
        lookups = cache.get(LOOKUPS_KEY)
        if lookups is None:
            lookups = load_igdb_lookups()
            cache.set(LOOKUPS_KEY, lookups, timeout=LOOKUP_SECONDS)
        if announced:
            catalog = fetch_announced_games(lookups, today=today)
        else:
            catalog = fetch_upcoming_games(lookups, today=today, popular_ids=scores)
        if not catalog.complete:
            raise ValueError("Incomplete IGDB release catalog.")
    except (RequestException, ValueError, TypeError, KeyError) as error:
        _back_off(retry_key, error, ERROR_RETRY_SECONDS)
        return None
    cache.delete(retry_key)
    fetched_at = timezone.now().astimezone(UTC)
    return _publish(catalog, scores, fetched_at, fetched_at, ANNOUNCED_KEY if announced else CATALOG_KEY)


def _refresh_dates_due(now, current):
    return (current is None or current.freshness == "stale") and not _retry_remaining(now, RETRY_KEY)


def _refresh_popularity_due(now, popularity):
    return (popularity is None or (now - popularity.fetched_at).total_seconds() >= POPULARITY_FRESH_SECONDS) and (
        not _retry_remaining(now, POPSCORE_RETRY_KEY)
    )


def _current_without_refresh(now, current, popularity):
    if _refresh_dates_due(now, current) or _refresh_popularity_due(now, popularity):
        return None
    if current is None:
        raise CatalogUnavailable(max(1, _retry_remaining(now, RETRY_KEY)))
    scores = popularity.scores if popularity is not None else {}
    return current if scores == current.snapshot.scores else None


def get_cached_catalog(*, version=None, announced=False):
    """Read the shared catalog. A pinned read never refreshes it."""
    now = timezone.now().astimezone(UTC)
    key = ANNOUNCED_KEY if announced else CATALOG_KEY
    current = _read_snapshot(now, key)
    if version is not None:
        if current is None or version != current.version:
            raise CatalogChanged
        return current
    if announced:
        if current and current.freshness == "fresh":
            return current
    elif ready := _current_without_refresh(now, current, cache.get(POPSCORE_KEY)):
        return ready
    if not _refresh_lock.acquire(blocking=False):
        return _stale_or_unavailable(current, 1)
    try:
        now = timezone.now().astimezone(UTC)
        current = _read_snapshot(now, key)
        if announced:
            if current and current.freshness == "fresh":
                return current
            if not _retry_remaining(now, ANNOUNCED_RETRY_KEY):
                if refreshed := _refresh_dates(now.date(), {}, announced=True):
                    return refreshed
            now = timezone.now().astimezone(UTC)
            retry = max(1, _retry_remaining(now, ANNOUNCED_RETRY_KEY))
            return _stale_or_unavailable(_read_snapshot(now, key), retry)
        popularity = cache.get(POPSCORE_KEY)
        if _refresh_popularity_due(now, popularity):
            popularity = _refresh_popularity()
        scores = popularity.scores if popularity is not None else {}
        now = timezone.now().astimezone(UTC)
        current = _read_snapshot(now)
        if _refresh_dates_due(now, current):
            ready = _refresh_dates(now.date(), scores)
            if ready is not None:
                return ready
        now = timezone.now().astimezone(UTC)
        current = _stale_or_unavailable(_read_snapshot(now), max(1, _retry_remaining(now, RETRY_KEY)))
        if scores != current.snapshot.scores:
            return _publish(current.snapshot.catalog, scores, current.snapshot.fetched_at, now)
        return current
    finally:
        _refresh_lock.release()


def release_month_choices(today):
    start = today.replace(day=1)
    for offset in range(25):
        month = add_calendar_months(start, offset)
        yield {"value": month.isoformat()[:7], "label": f"{month_name[month.month]} {month.year}"}


def _period_bounds(period, today, month):
    if month is not None:
        last = month.replace(day=monthrange(month.year, month.month)[1])
        return max(today, month), min(add_calendar_months(today, 24), last)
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


def select_catalog(
    read, *, q="", genre="", platform=None, period="next_12_months", sort="date_asc",
    month=None, igdb_id=None, preview=False, announced=False,
):
    """Filter the release records before choosing the card's displayed date."""
    today = read.today
    catalog = read.snapshot.catalog
    if announced:
        games = catalog.announced
    else:
        start, end = _period_bounds(period, today, month)
        horizon = add_calendar_months(today, 24)
        games = (*catalog.next_12_months, *catalog.later)
    genres = set()
    platforms = {}
    matches = []
    for game in games:
        available = game.releases if announced else tuple(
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
        if preview and game.has_released:
            continue
        if q.casefold() not in game.title.casefold() or (genre and genre.casefold() not in {
            name.casefold() for name in game.genres
        }):
            continue
        releases = tuple(
            release for release in available
            if (platform is None or release.platform.id == platform)
            and (announced or (start <= end and release.window.start <= end and release.window.end >= start))
        )
        if releases:
            matches.append(replace(game, releases=releases))

    # Preserve ID order for identical titles, and title order for date ties.
    matches.sort(key=lambda game: game.igdb_id)
    matches.sort(key=lambda game: game.title.casefold(), reverse=sort == "title_desc")
    if not announced and (sort.startswith("date_") or sort == "most_anticipated"):
        matches.sort(
            key=lambda game: max(today, game.primary_release.window.start), reverse=sort == "date_desc",
        )
    if sort == "most_anticipated":
        matches.sort(key=lambda game: -read.snapshot.scores.get(game.igdb_id, 0))
    later = period == "later" and month is None
    limit = LATER_GAME_LIMIT if later else NEAR_GAME_LIMIT
    limited = catalog.limited_sources
    if len(matches) > limit:
        limit_name = "later" if later else "next_12_months"
        limited = tuple(dict.fromkeys((*limited, limit_name)))
    filters = {
        "genres": sorted(genres, key=lambda name: (name.casefold(), name)),
        "platforms": [
            {"id": pk, "name": name}
            for pk, name in sorted(platforms.items(), key=lambda item: (item[1].casefold(), item[0]))
        ],
        "periods": [] if announced else [{"value": value, "label": label} for value, label in PERIODS],
        "sorts": [{"value": value, "label": label} for value, label in (ANNOUNCED_SORTS if announced else SORTS)],
        "months": [] if announced else list(release_month_choices(today)),
    }
    return CatalogSelection(tuple(matches[:limit]), filters, limited)
