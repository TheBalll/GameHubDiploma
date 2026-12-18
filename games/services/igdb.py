import re
import time
from datetime import UTC, datetime
from math import ceil
from threading import Lock

import requests
from django.conf import settings
from django.core.cache import cache

from .retry_after import provider_retry_seconds


IGDB_API_URL = "https://api.igdb.com/v4"
TWITCH_TOKEN_URL = "https://id.twitch.tv/oauth2/token"
HTTP_TIMEOUT = (3.05, 10)
RATE_LIMIT_KEY = "gamehub:igdb:retry"
ID_LIST_FIELDS = ("genres", "themes", "game_modes", "keywords", "similar_games")
RATING_FIELDS = ("rating", "aggregated_rating", "total_rating")
METADATA_FIELDS = (
    *ID_LIST_FIELDS, *RATING_FIELDS, *(f"{field}_count" for field in RATING_FIELDS),
    "cover.image_id", "updated_at",
)
NAMED_FEATURES = ("genres", "themes", "game_modes")
NAMED_METADATA_FIELDS = tuple(
    path for field in METADATA_FIELDS
    for path in ((field + ".id", field + ".name") if field in NAMED_FEATURES else (field,))
)
CATALOG_GAME_FIELDS = ", ".join((
    "id", "name", "summary", "first_release_date", "involved_companies.company.name",
    "involved_companies.developer", *NAMED_METADATA_FIELDS,
))

_access_token = None
_token_expires_at = 0
_query_lock = Lock()
_next_query_at = 0.0
_query_interval = 0.26


class IgdbRequestBudgetExhausted(RuntimeError):
    """The current enrichment run has reached its IGDB request limit."""


def igdb_cover_url(image_id, *, retina=False):
    if isinstance(image_id, str) and re.fullmatch(r"[A-Za-z0-9_-]+", image_id):
        size = "t_cover_big_2x" if retina else "t_cover_big"
        return f"https://images.igdb.com/igdb/image/upload/{size}/{image_id}.jpg"
    return None


def igdb_release_year(timestamp):
    if type(timestamp) is int:
        try:
            return datetime.fromtimestamp(timestamp, UTC).year
        except (ValueError, OverflowError, OSError):
            pass
    return None


def get_access_token():
    global _access_token, _token_expires_at

    if _access_token and time.time() < _token_expires_at:
        return _access_token

    response = requests.post(
        TWITCH_TOKEN_URL,
        data={
            "client_id": settings.IGDB_CLIENT_ID,
            "client_secret": settings.IGDB_CLIENT_SECRET,
            "grant_type": "client_credentials",
        },
        timeout=HTTP_TIMEOUT,
        allow_redirects=False,
    )

    response.raise_for_status()
    token_data = response.json()

    token = token_data.get("access_token") if isinstance(token_data, dict) else None
    lifetime = token_data.get("expires_in") if isinstance(token_data, dict) else None
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        raise ValueError("IGDB authentication returned an invalid token.")
    if type(lifetime) is not int or not 0 < lifetime <= 2**31 - 1:
        raise ValueError("IGDB authentication returned an invalid token lifetime.")
    _access_token = token
    _token_expires_at = time.time() + lifetime - min(60, lifetime / 2)

    return _access_token


def _send_query(endpoint, query, token):
    global _next_query_at

    delay = _next_query_at - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    _next_query_at = time.monotonic() + _query_interval
    return requests.post(
        f"{IGDB_API_URL}/{endpoint}",
        headers={"Client-ID": settings.IGDB_CLIENT_ID, "Authorization": f"Bearer {token}"},
        data=query, timeout=HTTP_TIMEOUT, allow_redirects=False,
    )


def query_igdb(endpoint, query):
    """Run a read-only query, renewing a rejected token at most once."""
    global _access_token, _token_expires_at

    if not _query_lock.acquire(timeout=5):
        raise requests.Timeout("IGDB is busy.")
    try:
        restriction = cache.get(RATE_LIMIT_KEY)
        if restriction:
            status, deadline = restriction
            remaining = ceil(deadline - time.time())
            if remaining > 0:
                limited = requests.Response()
                limited.status_code = status
                limited.headers["Retry-After"] = str(remaining)
                raise requests.HTTPError("IGDB is temporarily unavailable.", response=limited)
        try:
            response = _send_query(endpoint, query, get_access_token())
            if response.status_code == 401:
                _access_token = None
                _token_expires_at = 0
                response = _send_query(endpoint, query, get_access_token())
                if response.status_code == 401:
                    _access_token = None
                    _token_expires_at = 0
            response.raise_for_status()
            rows = response.json()
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise ValueError("IGDB returned an invalid result list.")
            return rows
        except requests.HTTPError as error:
            now = datetime.now(UTC)
            delay = provider_retry_seconds(error, now)
            if delay is not None:
                cache.set(RATE_LIMIT_KEY, (error.response.status_code, now.timestamp() + delay), timeout=delay)
            raise
    finally:
        _query_lock.release()


def get_games(limit=10, offset=0):
    if not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("Limit must be between 1 and 100.")

    if not isinstance(offset, int) or not 0 <= offset <= 10000:
        raise ValueError("Offset must be between 0 and 10000.")

    query = f"""
        fields {CATALOG_GAME_FIELDS};
        where total_rating_count > 20
              & cover != null
              & first_release_date != null;
        sort total_rating_count desc;
        limit {limit};
        offset {offset};
    """

    games = query_igdb("games", query)
    if not isinstance(games, list):
        raise ValueError("IGDB returned an unexpected catalog response.")
    return games


def search_games(name, limit=5):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Game name cannot be empty.")

    if not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError("Limit must be between 1 and 20.")

    # Escape special characters
    safe_name = (
        name.strip()
        .replace("\\", "\\\\")
        .replace('"', '\\"')
    )

    query = f"""
        search "{safe_name}";
        fields name, slug, first_release_date,
               cover.image_id, genres.name,
               involved_companies.company.name,
               involved_companies.developer;
        limit {limit};
    """

    games = query_igdb("games", query)
    if any(type(game.get("id")) is not int or not 0 < game["id"] <= 2**63 - 1
           or not isinstance(game.get("name"), str) or not game["name"].strip() for game in games):
        raise ValueError("IGDB returned an invalid search result.")

    # Normalize the searched title
    search_name = " ".join(
        name.casefold().split()
    )

    # Put exact matches first
    games.sort(
        key=lambda game: (
            " ".join(
                (game.get("name") or "").casefold().split()
            ) != search_name,
            (game.get("name") or "").casefold()
        )
    )

    return games


def get_game_by_id(igdb_id):
    if not isinstance(igdb_id, int) or igdb_id <= 0:
        raise ValueError("Invalid IGDB game ID.")

    query = f"""
        fields {CATALOG_GAME_FIELDS}, game_type.type;
        where id = {igdb_id};
        limit 1;
    """

    games = query_igdb("games", query)

    if not isinstance(games, list) or len(games) > 1:
        raise ValueError("IGDB returned an unexpected game response.")
    if not games:
        return None

    return games[0]

