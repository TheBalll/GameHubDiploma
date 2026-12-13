from calendar import month_name, monthrange
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from itertools import zip_longest
import re
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

from .igdb import igdb_cover_url, query_igdb


NEAR_GAME_LIMIT = 240
LATER_GAME_LIMIT = 120
RELEASE_QUERY_LIMIT = 260
GAME_BATCH_SIZE = 240
GAME_BATCH_COUNT = 2
POPULAR_CANDIDATE_LIMIT = 120
MAX_STEAM_APP_ID = 2**32 - 1

ALLOWED_GAME_TYPES = ("Main Game", "Remake", "Remaster", "Port")
EXCLUDED_GAME_STATUSES = ("Cancelled", "Rumored")
REGIONS = ("europe", "worldwide")
EXACT_FORMAT = "YYYYMMDD"
MONTH_FORMAT = "YYYYMM"
YEAR_FORMAT = "YYYY"
QUARTER_FORMATS = ("YYYYQ1", "YYYYQ2", "YYYYQ3", "YYYYQ4")
TBD_FORMAT = "TBD"
FULL_RELEASE = "Full Release"
EARLY_ACCESS = "Early Access"
CANCELLED = "Cancelled"
validate_official_url = URLValidator(schemes=["https"])

# One multiquery loads the reference tables independently of catalog refreshes.
LOOKUP_QUERIES = (
    ("date_formats", "format", (EXACT_FORMAT, MONTH_FORMAT, YEAR_FORMAT, *QUARTER_FORMATS, TBD_FORMAT)),
    ("release_date_regions", "region", REGIONS),
    ("release_date_statuses", "name", (FULL_RELEASE, EARLY_ACCESS, CANCELLED)),
    ("game_types", "type", ALLOWED_GAME_TYPES),
    ("game_statuses", "status", EXCLUDED_GAME_STATUSES),
)
GAME_FIELDS = (
    "id,name,slug,cover.image_id,artworks.image_id,screenshots.image_id,genres.name,game_type,game_status,"
    "first_release_date,websites.url,external_games.uid,external_games.url,external_games.external_game_source.name,"
    "release_dates.id,release_dates.date,release_dates.date_format,"
    "release_dates.y,release_dates.m,release_dates.d,release_dates.release_region,"
    "release_dates.status,release_dates.platform.id,release_dates.platform.name"
)


@dataclass(frozen=True)
class IgdbLookups:
    date_formats: dict[int, str]
    release_date_regions: dict[int, str]
    release_date_statuses: dict[int, str]
    game_types: dict[int, str]
    game_statuses: dict[int, str]


@dataclass(frozen=True)
class ReleaseWindow:
    precision: str
    start: date | None
    end: date | None
    display_date: str


@dataclass(frozen=True)
class Platform:
    id: int
    name: str


@dataclass(frozen=True)
class Release:
    platform: Platform
    region: str
    status: str | None
    window: ReleaseWindow
    countdown_days: int | None = None
    kind: str = "release"


@dataclass(frozen=True)
class UpcomingGame:
    igdb_id: int
    title: str
    slug: str | None
    igdb_url: str | None
    cover_url: str | None
    genres: tuple[str, ...]
    releases: tuple[Release, ...]
    background_url: str | None = None
    steam_app_ids: tuple[int, ...] = ()
    has_released: bool = False

    @property
    def primary_release(self):
        return self.releases[0]

    @property
    def platforms(self):
        platforms = {release.platform.id: release.platform for release in self.releases}
        return tuple(sorted(platforms.values(), key=lambda item: (item.name.casefold(), item.id)))


@dataclass(frozen=True)
class UpcomingCatalog:
    as_of: date
    next_12_months: tuple[UpcomingGame, ...]
    later: tuple[UpcomingGame, ...]
    limited_sources: tuple[str, ...]
    complete: bool = True
    shared_steam_ids: frozenset[int] = frozenset()
    announced: tuple[UpcomingGame, ...] = ()

    @property
    def limited(self):
        return bool(self.limited_sources)


def _reference_id(value, *, minimum=0):
    if isinstance(value, dict):
        value = value.get("id")
    return value if type(value) is int and minimum <= value <= 2**63 - 1 else None


def _name(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _objects(value):
    return (item for item in value if isinstance(item, dict)) if isinstance(value, list) else ()


def _date_label(day):
    return f"{month_name[day.month]} {day.day}, {day.year}"


def _steam_app_id_from_url(value):
    if not isinstance(value, str) or re.search(r"[\\\s\x00-\x1f\x7f]", value):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme == "https" and url.netloc.lower() == "store.steampowered.com":
        match = re.fullmatch(r"/app/([1-9][0-9]{0,9})(?:/[A-Za-z0-9_%-]+)?/?", url.path)
        if match and int(match[1]) <= MAX_STEAM_APP_ID:
            return int(match[1])
    return None


def _igdb_steam_ids(row):
    app_ids = {
        app_id for website in _objects(row.get("websites"))
        if (app_id := _steam_app_id_from_url(website.get("url"))) is not None
    }
    for external in _objects(row.get("external_games")):
        source = external.get("external_game_source")
        if not isinstance(source, dict) or str(source.get("name", "")).casefold() != "steam":
            continue
        uid = external.get("uid")
        if isinstance(uid, str) and re.fullmatch(r"[1-9][0-9]{0,9}", uid) and int(uid) <= MAX_STEAM_APP_ID:
            app_ids.add(int(uid))
        if (app_id := _steam_app_id_from_url(external.get("url"))) is not None:
            app_ids.add(app_id)
    return tuple(sorted(app_ids))


def _background_url(row):
    for field in ("artworks", "screenshots"):
        for image in _objects(row.get(field)):
            image_id = image.get("image_id")
            if isinstance(image_id, str) and re.fullmatch(r"[A-Za-z0-9_-]+", image_id):
                return f"https://images.igdb.com/igdb/image/upload/t_screenshot_big/{image_id}.jpg"
    return None


def _id_list(values):
    return "(" + ",".join(str(value) for value in sorted(values)) + ")"


def _lookup_ids(table, *names):
    ids = [key for key, label in table.items() if label in names]
    return str(ids[0]) if len(ids) == 1 else _id_list(ids)


def _multiquery(queries):
    body = "\n".join(f'query {endpoint} "{name}" {{ {query} }};' for endpoint, name, query in queries)
    response = query_igdb("multiquery", body)
    if not isinstance(response, list):
        raise ValueError("Invalid IGDB multiquery response.")

    results = {}
    for part in response:
        if not isinstance(part, dict) or not isinstance(part.get("name"), str):
            raise ValueError("Invalid IGDB multiquery entry.")
        name = part["name"]
        if name in results or not isinstance(part.get("result"), list) or part.get("errors"):
            raise ValueError(f"Invalid IGDB result for {name}.")
        results[name] = part["result"]
    if results.keys() != {name for _, name, _ in queries}:
        raise ValueError("Incomplete IGDB multiquery response.")
    return results


def load_igdb_lookups():
    """Load the reference IDs once, so callers can reuse them across refreshes."""
    results = _multiquery([
        (endpoint, endpoint, f"fields id,{field}; limit 50;")
        for endpoint, field, _ in LOOKUP_QUERIES
    ])
    tables = {}
    for endpoint, field, required in LOOKUP_QUERIES:
        table = {}
        for row in results[endpoint]:
            if isinstance(row, dict):
                key, label = _reference_id(row), _name(row.get(field))
                if key is not None and label is not None:
                    if key in table or label in table.values():
                        raise ValueError(f"Duplicate IGDB reference in {endpoint}.")
                    table[key] = label
        if not set(required).issubset(table.values()):
            raise ValueError(f"Incomplete IGDB lookup for {endpoint}.")
        tables[endpoint] = table
    return IgdbLookups(**tables)


def _utc_date(timestamp):
    if type(timestamp) is int:
        try:
            return datetime.fromtimestamp(timestamp, UTC).date()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _last_day(year, month):
    return date(year, month, monthrange(year, month)[1])


def normalize_release_window(row, lookups):
    """Convert provider precision to an inclusive range of UTC calendar dates."""
    if not isinstance(row, dict):
        return None
    precision = lookups.date_formats.get(_reference_id(row.get("date_format")))
    timestamp = row.get("date")
    timestamp_date = _utc_date(timestamp)
    year, month, day = (row.get(key) for key in ("y", "m", "d"))
    if timestamp is not None and timestamp_date is None:
        return None
    if any(value is not None and type(value) is not int for value in (year, month, day)):
        return None

    if precision == TBD_FORMAT:
        if all(value is None for value in (timestamp, year, month, day)):
            return ReleaseWindow(precision, None, None, "Release Date TBA")
        return None
    if precision == EXACT_FORMAT:
        if timestamp_date is None or any(
            value is not None and value != expected for value, expected in
            zip((year, month, day), (timestamp_date.year, timestamp_date.month, timestamp_date.day))
        ):
            return None
        return ReleaseWindow(precision, timestamp_date, timestamp_date, _date_label(timestamp_date))

    if year is None or not 1 <= year <= 9999:
        return None
    if precision == MONTH_FORMAT and month is not None and 1 <= month <= 12:
        start, end = date(year, month, 1), _last_day(year, month)
        label = f"{month_name[month]} {year}"
    elif precision in QUARTER_FORMATS:
        quarter = QUARTER_FORMATS.index(precision) + 1
        start, end = date(year, 3 * quarter - 2, 1), _last_day(year, 3 * quarter)
        label = f"Q{quarter} {year}"
    elif precision == YEAR_FORMAT:
        start, end = date(year, 1, 1), date(year, 12, 31)
        label = str(year)
    else:
        return None
    if timestamp_date is not None and not start <= timestamp_date <= end:
        return None
    if month is not None and not start.month <= month <= end.month:
        return None
    if day is not None and not 1 <= day <= (monthrange(year, month)[1] if month else 31):
        return None
    return ReleaseWindow(precision, start, end, label)


def _normalize_release(row, lookups):
    if not isinstance(row, dict) or not isinstance(row.get("platform"), dict):
        return None
    raw_platform = row["platform"]
    platform_id = _reference_id(raw_platform, minimum=1)
    platform_name = _name(raw_platform.get("name"))
    region = lookups.release_date_regions.get(_reference_id(row.get("release_region")))
    status = lookups.release_date_statuses.get(_reference_id(row.get("status")))
    if platform_id is None or platform_name is None or region is None:
        return None
    if row.get("status") is not None and status is None:
        return None
    window = normalize_release_window(row, lookups)
    if window is None:
        if status != CANCELLED:
            return None
        window = ReleaseWindow(TBD_FORMAT, None, None, "Release Date TBA")
    return Release(Platform(platform_id, platform_name), region, status, window)


def _overlap(first, second):
    return first.start is not None and second.start is not None and (
        first.start <= second.end and second.start <= first.end
    )


def _blocked_by_cancellation(release, history):
    return any(
        other.status == CANCELLED and (other.window.start is None or _overlap(release.window, other.window))
        for other in history
    )


def _was_released(release, history, today, game_status):
    window = release.window
    if window.precision != EXACT_FORMAT or window.end > today:
        return False
    if release.status is None and game_status == "Released":
        return not any(
            other.region == release.region and other.status not in (None, FULL_RELEASE)
            and (other.window.start is None or _overlap(window, other.window))
            for other in history
        )
    return release.status == FULL_RELEASE and not _blocked_by_cancellation(
        release, (other for other in history if other.region == release.region)
    )


def _is_upcoming(release, today, end, game_status, history):
    window = release.window
    if window.start is None or window.start > end or window.end < today:
        return False
    if window.precision == EXACT_FORMAT and window.start == today:
        return False
    if release.status is None:
        if game_status in ("Alpha", "Beta", EARLY_ACCESS, "Offline", "Delisted"):
            return False
        return not any(
            other.status not in (None, FULL_RELEASE) and _overlap(window, other.window)
            for other in history
        )
    return release.status == FULL_RELEASE


def _release_key(release, today):
    window = release.window
    return (
        max(window.start, today), window.precision != EXACT_FORMAT, window.end, window.start,
        release.platform.name.casefold(), release.platform.name, release.platform.id,
    )


def _cancellation_scope(history, region):
    return (row for row in history if row.region == region or (region == "worldwide" and row.region == "europe"))


def _resolve_platform(history, today, end, game_status):
    europe = [row for row in history if row.region == "europe"]
    worldwide = [row for row in history if row.region == "worldwide"]

    for regional_history in (europe, worldwide):
        if any(_was_released(row, regional_history, today, game_status) for row in regional_history):
            return []
        candidates = {}
        for row in regional_history:
            if not _is_upcoming(row, today, end, game_status, regional_history):
                continue
            if _blocked_by_cancellation(row, _cancellation_scope(history, row.region)):
                continue
            current = candidates.get(row.window)
            if current is None or (row.status is not None, row.platform.name) > (
                current.status is not None, current.platform.name
            ):
                candidates[row.window] = row
        if candidates:
            break

    # An exact date supersedes a broader window for the same platform and region.
    exact_windows = [window for window in candidates if window.precision == EXACT_FORMAT]
    selected = [
        row for window, row in candidates.items()
        if window.precision == EXACT_FORMAT or not any(_overlap(window, exact) for exact in exact_windows)
    ]
    unique_date = len(selected) == 1 and selected[0].window.precision == EXACT_FORMAT
    return [
        replace(row, countdown_days=(row.window.start - today).days) if unique_date else row
        for row in selected
    ]


def _release_kind(release, platform_history, released_platforms, today):
    if release.status == FULL_RELEASE and any(
        other.status == EARLY_ACCESS and other.region in REGIONS
        and other.window.end is not None and other.window.end <= today
        and other.window.end < release.window.start
        and not _blocked_by_cancellation(other, _cancellation_scope(platform_history, other.region))
        for other in platform_history
    ):
        return "full_release_after_early_access"
    if released_platforms and release.platform.id not in released_platforms:
        return "port"
    return "release"


def _normalize_game(row, lookups, today, end):
    game_id = _reference_id(row, minimum=1)
    title = _name(row.get("name"))
    game_type = lookups.game_types.get(_reference_id(row.get("game_type")))
    game_status = lookups.game_statuses.get(_reference_id(row.get("game_status")))
    if game_id is None or title is None or game_type not in ALLOWED_GAME_TYPES:
        return None
    if game_status in EXCLUDED_GAME_STATUSES or (row.get("game_status") is not None and game_status is None):
        return None
    if not isinstance(row.get("release_dates"), list):
        return None

    by_platform = defaultdict(list)
    for raw_release in row["release_dates"]:
        release = _normalize_release(raw_release, lookups)
        if release is not None:
            by_platform[release.platform.id].append(release)

    released_platforms = {
        platform_id for platform_id, history in by_platform.items()
        if any(_was_released(release, history, today, game_status) for release in history)
    }
    releases = []
    for history in by_platform.values():
        for release in _resolve_platform(history, today, end, game_status):
            kind = _release_kind(release, history, released_platforms, today)
            releases.append(replace(release, kind=kind))
    if not releases:
        return None

    first_release = _utc_date(row.get("first_release_date"))
    has_released = bool(released_platforms) or (
        game_status == "Released" and first_release is not None and first_release <= today
    )
    return _game_card(row, game_id, title, sorted(releases, key=lambda release: _release_key(release, today)), has_released)


def _game_card(row, game_id, title, releases, has_released=False):
    slug = _name(row.get("slug"))
    slug = slug if slug and re.fullmatch(r"[a-z0-9]+(?:-+[a-z0-9]+)*", slug) else None
    igdb_url = f"https://www.igdb.com/games/{slug}" if slug else None
    cover = row.get("cover")
    cover_url = igdb_cover_url(cover.get("image_id"), retina=True) if isinstance(cover, dict) else None
    raw_genres = row.get("genres")
    raw_genres = raw_genres if isinstance(raw_genres, list) else []
    genres = {_name(item.get("name")) for item in raw_genres if isinstance(item, dict)} - {None}
    return UpcomingGame(
        game_id, title, slug, igdb_url, cover_url, tuple(sorted(genres, key=lambda name: (name.casefold(), name))),
        tuple(releases),
        background_url=_background_url(row), steam_app_ids=_igdb_steam_ids(row),
        has_released=has_released,
    )


def _has_announcement_source(row, shared_steam_ids):
    """Require a public listing alongside IGDB's explicit undated release record."""
    for site in _objects(row.get("websites")):
        url = _name(site.get("url"))
        if not url:
            continue
        app_id = _steam_app_id_from_url(url)
        if app_id and app_id not in shared_steam_ids:
            return True
        kind = site.get("type")
        if site.get("trusted") is not True or not isinstance(kind, dict) or str(kind.get("type", "")).casefold() != "official":
            continue
        try:
            validate_official_url(url)
            parts = urlsplit(url)
            if (parts.username is None and parts.port in (None, 443) and parts.hostname
                    and "." in parts.hostname and parts.hostname != "store.steampowered.com"):
                return True
        except (ValidationError, ValueError):
            continue
    return False


def _announced_game(row, lookups, shared_steam_ids):
    game_id = _reference_id(row, minimum=1)
    title = _name(row.get("name"))
    if not game_id or not title or lookups.game_types.get(_reference_id(row.get("game_type"))) not in ALLOWED_GAME_TYPES:
        return None
    if row.get("first_release_date") is not None or not _has_announcement_source(row, shared_steam_ids):
        return None
    if row.get("game_status") is not None and lookups.game_statuses.get(_reference_id(row["game_status"])) != "Announced":
        return None
    if not isinstance(row.get("release_dates"), list):
        return None
    platforms = {}
    for record in row["release_dates"]:
        release = _normalize_release(record, lookups)
        # A dated release, cancellation or unclear record anywhere makes the claim unsafe.
        if not release or release.window.precision != TBD_FORMAT or release.status != FULL_RELEASE:
            return None
        if release.region in REGIONS:
            platforms[release.platform.id] = release
    if not platforms:
        return None
    releases = sorted(platforms.values(), key=lambda item: (item.platform.name.casefold(), item.platform.id))
    return _game_card(row, game_id, title, releases)


def fetch_announced_games(lookups, *, today):
    """Fetch one bounded selection only when the undated tab is opened."""
    regions = _lookup_ids(lookups.release_date_regions, *REGIONS)
    types = _lookup_ids(lookups.game_types, *ALLOWED_GAME_TYPES)
    full = _lookup_ids(lookups.release_date_statuses, FULL_RELEASE)
    tbd = _lookup_ids(lookups.date_formats, TBD_FORMAT)
    response = query_igdb("games", (
        f"fields {GAME_FIELDS},websites.type.type,websites.trusted; "
        f"where game_type = {types} & first_release_date = null & websites != null "
        f"& release_dates.release_region = {regions} & release_dates.status = {full} "
        f"& release_dates.date_format = {tbd}; sort updated_at desc; limit {GAME_BATCH_SIZE};"
    ))
    if not isinstance(response, list):
        raise ValueError("Invalid IGDB announcements response.")
    rows = {}
    for row in response[:GAME_BATCH_SIZE]:
        game_id = _reference_id(row, minimum=1)
        if not isinstance(row, dict) or not game_id or (game_id in rows and row != rows[game_id]):
            raise ValueError("Incomplete or conflicting IGDB announcements.")
        rows[game_id] = row
    claims = Counter(app_id for row in rows.values() for app_id in _igdb_steam_ids(row))
    shared = frozenset(app_id for app_id, count in claims.items() if count > 1)
    games = tuple(game for row in rows.values() if (game := _announced_game(row, lookups, shared)))
    limited = ("announced",) if len(response) >= GAME_BATCH_SIZE else ()
    return UpcomingCatalog(today, (), (), limited, announced=games, shared_steam_ids=shared)


def add_calendar_months(day, months):
    year, month_index = divmod(day.year * 12 + day.month - 1 + months, 12)
    month = month_index + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def discovery_periods(today):
    """Split near dates into quarters and the second year into two halves."""
    start = today + timedelta(days=1)
    for months in (3, 6, 9, 12, 18, 24):
        end = add_calendar_months(today, months)
        yield start, end
        start = end + timedelta(days=1)


def _coarse_condition(start, end, formats, *, include_ongoing):
    # Month timestamps can point to the first day, even in a month still in progress.
    years = []
    for year in range(start.year, end.year + 1):
        first_month = start.month if year == start.year else 1
        last_month = end.month if year == end.year else 12
        quarters = [
            label for month, label in zip((1, 4, 7, 10), QUARTER_FORMATS)
            if month <= last_month and (month >= first_month or (include_ongoing and month + 2 >= first_month))
        ]
        months = _id_list(range(first_month, last_month + 1))
        month_format = _lookup_ids(formats, MONTH_FORMAT)
        if first_month == 1 or include_ongoing:
            quarters.append(YEAR_FORMAT)
        condition = f"(date_format = {month_format} & m = {months})"
        if quarters:
            condition += f" | date_format = {_lookup_ids(formats, *quarters)}"
        years.append(f"(y = {year} & ({condition}))")
    return "(" + " | ".join(years) + ")"


def _discovery_queries(lookups, today, near_end, later_end):
    regions = _lookup_ids(lookups.release_date_regions, *REGIONS)
    types = _lookup_ids(lookups.game_types, *ALLOWED_GAME_TYPES)
    excluded = _lookup_ids(lookups.game_statuses, *EXCLUDED_GAME_STATUSES)
    full = _lookup_ids(lookups.release_date_statuses, FULL_RELEASE)
    day_format = _lookup_ids(lookups.date_formats, EXACT_FORMAT)
    common = (
        f"release_region = {regions} & game.game_type = {types} "
        f"& (game.game_status = null | game.game_status != {excluded}) & (status = null | status = {full})"
    )
    queries = []
    exact_names = ("near_exact", "near_exact_2", "near_exact_3", "near_exact_4", "later_exact", "later_exact_2")
    for name, (start, end) in zip(exact_names, discovery_periods(today)):
        lower = int(datetime.combine(start, datetime.min.time(), UTC).timestamp())
        upper = int(datetime.combine(end + timedelta(days=1), datetime.min.time(), UTC).timestamp())
        exact = f"date_format = {day_format} & date >= {lower} & date < {upper}"
        query = f"fields id,game; where {common} & {exact}; sort date asc; limit {RELEASE_QUERY_LIMIT};"
        queries.append(("release_dates", name, query))
    six_months = add_calendar_months(today, 6)
    eighteen_months = add_calendar_months(today, 18)
    for name, start, end in (
        ("near_coarse", today, six_months),
        ("near_coarse_2", six_months + timedelta(days=1), near_end),
        ("later_coarse", near_end + timedelta(days=1), eighteen_months),
        ("later_coarse_2", eighteen_months + timedelta(days=1), later_end),
    ):
        coarse = _coarse_condition(start, end, lookups.date_formats, include_ongoing=start == today)
        query = f"fields id,game; where {common} & {coarse}; sort date asc; limit {RELEASE_QUERY_LIMIT};"
        queries.append(("release_dates", name, query))
    return queries


def _interleave_ids(*lanes):
    return tuple(dict.fromkeys(game_id for group in zip_longest(*lanes) for game_id in group if game_id is not None))


def _candidate_ids(results):
    lanes = {
        name: tuple(dict.fromkeys(
            game_id for row in rows[:RELEASE_QUERY_LIMIT] if isinstance(row, dict)
            if (game_id := _reference_id(row.get("game"), minimum=1)) is not None
        ))
        for name, rows in results.items()
    }
    near = _interleave_ids(*(ids for name, ids in lanes.items() if name.startswith("near_")))
    near_selected = set(near[:NEAR_GAME_LIMIT])
    later = tuple(
        game_id for game_id in _interleave_ids(*(ids for name, ids in lanes.items() if name.startswith("later_")))
        if game_id not in near_selected
    )
    # Reserve slots for both horizons before sharing the remaining slots.
    remaining = _interleave_ids(near[NEAR_GAME_LIMIT:], later[LATER_GAME_LIMIT:])
    return tuple(dict.fromkeys((*near[:NEAR_GAME_LIMIT], *later[:LATER_GAME_LIMIT], *remaining)))


def _fetch_game_rows(candidate_ids):
    rows = {}
    for start in range(0, len(candidate_ids), GAME_BATCH_SIZE):
        batch = candidate_ids[start:start + GAME_BATCH_SIZE]
        response = query_igdb("games", f"fields {GAME_FIELDS}; where id = {_id_list(batch)}; limit {len(batch)};")
        if not isinstance(response, list):
            raise ValueError("Invalid IGDB games response.")
        for row in response:
            if not isinstance(row, dict):
                continue
            game_id = _reference_id(row, minimum=1)
            if game_id in batch:
                if game_id in rows and rows[game_id] != row:
                    raise ValueError(f"Conflicting IGDB game records for {game_id}.")
                rows[game_id] = row
    return rows.values()


def fetch_upcoming_games(lookups=None, *, today=None, popular_ids=()):
    """Fetch a bounded, read-only catalog. Reuse lookups to refresh in at most three requests."""
    if lookups is None:
        lookups = load_igdb_lookups()
    if today is None:
        today = datetime.now(UTC).date()
    near_end, later_end = add_calendar_months(today, 12), add_calendar_months(today, 24)

    queries = _discovery_queries(lookups, today, near_end, later_end)
    response = _multiquery(queries)
    results = {name: response[name] for _, name, _ in queries}
    limited = [
        name for prefix in ("near_", "later_") for name, rows in results.items()
        if name.startswith(prefix) and len(rows) >= RELEASE_QUERY_LIMIT
    ]
    date_ids = _candidate_ids(results)
    # Popularity provides a small candidate group. All candidates use the same release rules.
    popular_ids = tuple(popular_ids)[:POPULAR_CANDIDATE_LIMIT]
    candidates = tuple(dict.fromkeys((*popular_ids, *date_ids)))
    capacity = GAME_BATCH_SIZE * GAME_BATCH_COUNT
    if len(candidates) > capacity:
        limited.append("metadata")
    requested = candidates[:capacity]
    fetched = {row["id"]: row for row in _fetch_game_rows(requested)}
    rows = [fetched[pk] for pk in requested if pk in fetched]
    required_ids = set(requested).intersection(date_ids)
    complete = required_ids.issubset(fetched) and all(
        isinstance(fetched[pk].get("release_dates"), list) and fetched[pk]["release_dates"]
        and _name(fetched[pk].get("name")) and _reference_id(fetched[pk].get("game_type")) in lookups.game_types
        for pk in required_ids
    ) and all(
        isinstance(row, dict) and _reference_id(row.get("game"), minimum=1) is not None
        for group in results.values() for row in group
    )
    games = []
    for row in rows:
        game = _normalize_game(row, lookups, today, later_end)
        if game is not None:
            games.append(game)
    steam_claims = Counter(app_id for row in rows for app_id in _igdb_steam_ids(row))

    near = [game for game in games if game.primary_release.window.start <= near_end]
    later = [game for game in games if game.primary_release.window.start > near_end]
    if len(near) > NEAR_GAME_LIMIT:
        limited.append("next_12_months")
    if len(later) > LATER_GAME_LIMIT:
        limited.append("later")

    def by_date(game):
        return max(game.primary_release.window.start, today), game.title.casefold(), game.igdb_id

    return UpcomingCatalog(
        today, tuple(sorted(near[:NEAR_GAME_LIMIT], key=by_date)),
        tuple(sorted(later[:LATER_GAME_LIMIT], key=by_date)), tuple(limited), complete,
        frozenset(app_id for app_id, count in steam_claims.items() if count > 1),
    )
