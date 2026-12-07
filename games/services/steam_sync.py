from datetime import UTC, datetime, timedelta
from uuid import uuid4

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Q
from django.utils import timezone

from games.models import Game, SteamAccount, SteamIntegrationGate, SteamOwnedGame
from games.steam_service import SteamSyncError, get_owned_games

from .catalog_identity import write_catalog


OWNED_GAMES = SteamIntegrationGate.Key.OWNED_GAMES
Result = SteamAccount.SyncResult
SYNC_MESSAGES = {
    "disconnected": "Connect your Steam account to sync your library.",
    "connected": "Your Steam account is connected.",
    "syncing": "Syncing your Steam library…",
    "fresh": "Your Steam library is up to date.",
    "disabled": "Automatic sync is disabled.",
    "cooldown": "Please wait before syncing your Steam library again.",
    "superseded": "This sync ended before its result could be saved. Check your connection and try again.",
    "busy": "GameHub could not update your Steam library right now. Please try again.",
    Result.SUCCESS: "Steam library synced successfully.",
    Result.UNAVAILABLE: "Steam did not provide any visible games. Check your Steam Game details settings if you want to share your library.",
    Result.INVALID: "Steam returned incomplete library data. Please try again later.",
    Result.RATE_LIMITED: "Steam has temporarily limited sync requests. Please try again later.",
    Result.TEMPORARY_ERROR: "Steam library sync failed. Please try again later.",
}


def integration_retry_after(key, now):
    return SteamIntegrationGate.objects.filter(
        key=key, retry_after__gt=now,
    ).values_list("retry_after", flat=True).first()


def extend_integration_retry_after(key, deadline):
    # Call inside the same serialized write as the operation reporting the limit.
    SteamIntegrationGate.objects.get_or_create(key=key)
    SteamIntegrationGate.objects.filter(
        Q(retry_after__isnull=True) | Q(retry_after__lt=deadline), pk=key,
    ).update(retry_after=deadline)


def _later(*timestamps):
    return max((value for value in timestamps if value is not None), default=None)


def _auto_due_at(account):
    last_activity = _later(account.last_sync_attempt_at, account.last_synced_at)
    if last_activity is not None:
        return last_activity + timedelta(seconds=settings.STEAM_AUTO_SYNC_SECONDS)
    return None


def _skip_reason(account, mode, now, provider_retry):
    if account is None:
        return "disconnected"
    if account.sync_lease_expires_at is not None and account.sync_lease_expires_at > now:
        return "syncing"
    if mode == "auto" and not account.auto_sync_enabled:
        return "disabled"
    if mode == "initial" and (account.last_sync_attempt_at or account.last_synced_at):
        return "fresh"
    next_allowed = _later(account.next_sync_allowed_at, provider_retry)
    if next_allowed is not None and next_allowed > now:
        return "cooldown"
    auto_due = _auto_due_at(account)
    if mode == "auto" and auto_due is not None and auto_due > now:
        return "fresh" if not account.last_sync_result or account.last_sync_result == Result.SUCCESS else "cooldown"
    return None


def sync_status(account, *, games_count=None):
    now = timezone.now()
    result = ""
    next_allowed = next_auto = lease_expires = None
    status = "disconnected"
    if account is not None:
        provider_retry = integration_retry_after(OWNED_GAMES, now)
        next_allowed = _later(account.next_sync_allowed_at, provider_retry)
        next_auto = _later(next_allowed, _auto_due_at(account))
        lease_expires = account.sync_lease_expires_at if account.sync_lease_expires_at and account.sync_lease_expires_at > now else None
        result = account.last_sync_result
        status = _skip_reason(account, "manual", now, provider_retry)
        if status is None:
            if account.sync_lease_token is not None:
                status = "superseded"
            elif result and result != Result.SUCCESS:
                status = result
            elif account.last_synced_at and _auto_due_at(account) > now:
                status = "fresh"
            else:
                status = "connected" if account.auto_sync_enabled else "disabled"
        if games_count is None:
            games_count = account.owned_games.count()
    return {
        "connected": account is not None,
        "connection_id": account.pk if account else None,
        "auto_sync_enabled": account.auto_sync_enabled if account else False,
        "games_count": games_count or 0,
        "auto_interval_seconds": settings.STEAM_AUTO_SYNC_SECONDS,
        "status": status,
        "message": SYNC_MESSAGES[result if status == "cooldown" and result and result != Result.SUCCESS else status],
        "last_sync_result": result,
        "last_synced_at": account.last_synced_at if account else None,
        "last_sync_attempt_at": account.last_sync_attempt_at if account else None,
        "server_time_ms": int(now.timestamp() * 1000),
        "next_allowed_at": next_allowed if next_allowed and next_allowed > now else None,
        "next_auto_at": next_auto if next_auto and next_auto > now else None,
        "lease_expires_at": lease_expires,
    }


def _last_played(value, now):
    if type(value) is int and 0 < value <= now.timestamp():
        return datetime.fromtimestamp(value, tz=UTC)
    return None


def _save_owned_games(account_id, games, now):
    existing = {row.steam_app_id: row for row in SteamOwnedGame.objects.filter(steam_account_id=account_id)}
    needs_link = [item["appid"] for item in games
                  if item["appid"] not in existing or existing[item["appid"]].game_id is None]
    catalog = Game.objects.only("id", "steam_id").in_bulk(needs_link, field_name="steam_id")
    new, changed = [], []
    fields = ("name", "playtime_minutes", "last_played_at", "game_id")
    for item in games:
        app_id = item["appid"]
        row = existing.get(app_id)
        if row is None:
            row = SteamOwnedGame(steam_account_id=account_id, steam_app_id=app_id, name=f"Steam App {app_id}")
        before = tuple(getattr(row, field) for field in fields)
        name = item.get("name")
        if isinstance(name, str) and name.strip() and "\x00" not in name:
            # JSON can contain escaped Unicode surrogates that SQLite cannot store.
            clean_name = name.strip().encode("utf-8", errors="ignore").decode("utf-8").strip()
            if clean_name:
                row.name = clean_name[:255]
        minutes = item.get("playtime_forever")
        if type(minutes) is int and 0 <= minutes <= 2**31 - 1:
            row.playtime_minutes = minutes
        row.last_played_at = _later(row.last_played_at, _last_played(item.get("rtime_last_played"), now))
        if row.game_id is None and app_id in catalog:
            row.game_id = catalog[app_id].pk
        if row.pk is None:
            new.append(row)
        elif before != tuple(getattr(row, field) for field in fields):
            row.updated_at = now
            changed.append(row)

    SteamOwnedGame.objects.bulk_create(new)
    # Each changed row uses up to 11 bind parameters in the bulk UPDATE.
    SteamOwnedGame.objects.bulk_update(changed, (*fields, "updated_at"), batch_size=80)


def sync_steam_library(user_id, *, mode="manual", initial_account_id=None):
    accounts = SteamAccount.objects.filter(user_id=user_id)
    if initial_account_id is not None:
        accounts = accounts.filter(pk=initial_account_id)

    def check(lock=False):
        account = (accounts.select_for_update() if lock else accounts).first()
        now = timezone.now()
        provider_retry = integration_retry_after(OWNED_GAMES, now) if account else None
        return account, now, _skip_reason(account, mode, now, provider_retry)

    account, _, skip = check()
    if skip:
        return skip

    token = uuid4()

    def claim():
        account, now, skip = check(lock=True)
        if skip:
            return account, skip
        accounts.filter(pk=account.pk).update(
            last_sync_attempt_at=now,
            next_sync_allowed_at=now + timedelta(seconds=settings.STEAM_MANUAL_SYNC_COOLDOWN_SECONDS),
            sync_lease_token=token,
            sync_lease_expires_at=now + timedelta(seconds=settings.STEAM_SYNC_LEASE_SECONDS),
        )
        return account, None

    account, skip = write_catalog(claim)
    if skip:
        return skip

    games = retry_after = None
    result = Result.SUCCESS
    try:
        games = get_owned_games(account.steam_id)
    except SteamSyncError as error:
        result, retry_after = error.result, error.retry_after

    def finish(outcome):
        if retry_after is not None:
            extend_integration_retry_after(OWNED_GAMES, retry_after)
        now = timezone.now()
        owner = accounts.filter(pk=account.pk, sync_lease_token=token, sync_lease_expires_at__gt=now)
        fields = {"last_sync_result": outcome, "sync_lease_token": None, "sync_lease_expires_at": None}
        if outcome == Result.SUCCESS:
            fields["last_synced_at"] = now
        if not owner.update(**fields):
            return "superseded"
        if outcome == Result.SUCCESS:
            _save_owned_games(account.pk, games, now)
        return outcome

    try:
        return write_catalog(lambda: finish(result))
    except DatabaseError:
        # A failed write rolls back the complete snapshot before a failure is recorded.
        return write_catalog(lambda: finish(Result.TEMPORARY_ERROR))
