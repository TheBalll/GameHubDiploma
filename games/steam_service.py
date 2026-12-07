import json
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.utils import timezone

from .models import SteamAccount
from .services.retry_after import retry_after_seconds


STEAM_OWNED_GAMES_URL = "https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
Result = SteamAccount.SyncResult


class SteamSyncError(Exception):
    def __init__(self, result, *, retry_after=None):
        super().__init__(result)
        self.result = result
        self.retry_after = retry_after


def retry_deadline(seconds, now):
    try:
        return now + timedelta(seconds=seconds)
    except OverflowError:
        return datetime.max.replace(tzinfo=UTC)


def get_owned_games(steam_id):
    api_key = settings.STEAM_API_KEY
    if not api_key:
        raise SteamSyncError(Result.TEMPORARY_ERROR)

    parameters = {
        "steamid": steam_id,
        "include_appinfo": 1,
        "include_played_free_games": 1,
        "include_free_sub": 1,
        "include_all_free_games": 1,
        "format": "json",
    }
    request = Request(STEAM_OWNED_GAMES_URL + "?" + urlencode(parameters),
                      headers={"Accept": "application/json"}, method="GET")
    # Keep the Steam key outside the URL and do not forward it on redirects.
    request.add_unredirected_header("x-webapi-key", api_key)

    try:
        with urlopen(request, timeout=15) as response:
            data = json.load(response)
    except HTTPError as error:
        header = error.headers.get("Retry-After") if error.headers else None
        if error.code == 429 or (error.code == 503 and header):
            now = timezone.now()
            delay = retry_after_seconds(header, now, default=settings.STEAM_MANUAL_SYNC_COOLDOWN_SECONDS)
            raise SteamSyncError(Result.RATE_LIMITED, retry_after=retry_deadline(delay, now)) from None
        raise SteamSyncError(Result.TEMPORARY_ERROR) from None
    except (URLError, TimeoutError, OSError):
        raise SteamSyncError(Result.TEMPORARY_ERROR) from None
    except (ValueError, RecursionError):
        raise SteamSyncError(Result.INVALID) from None

    result = data.get("response") if isinstance(data, dict) else None
    if not isinstance(result, dict):
        raise SteamSyncError(Result.INVALID)
    count = result.get("game_count")
    games = result.get("games")
    if not result or (type(count) is int and count == 0 and games in (None, [])):
        raise SteamSyncError(Result.UNAVAILABLE)
    if type(count) is not int or count < 1 or not isinstance(games, list) or len(games) != count:
        raise SteamSyncError(Result.INVALID)

    seen = set()
    for item in games:
        app_id = item.get("appid") if isinstance(item, dict) else None
        if type(app_id) is not int or not 0 < app_id <= 2**32 - 1 or app_id in seen:
            raise SteamSyncError(Result.INVALID)
        seen.add(app_id)
    return games
