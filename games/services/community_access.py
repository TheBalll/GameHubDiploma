import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.db import connection


ASSET_PATH = re.compile(r"\A/games-demo-assets/[a-z0-9-]+\.png\Z")


def asset_path(url):
    try:
        parts = urlsplit(url or "")
        if parts.hostname not in {None, "127.0.0.1", "::1", "localhost"}:
            return ""
        return parts.path if ASSET_PATH.fullmatch(parts.path) else ""
    except ValueError:
        return ""


def visible_game_cover(url, demo_access):
    path = asset_path(url)
    if not path:
        return url
    return path if demo_access else ""


@dataclass(frozen=True)
class DemoAccount:
    username: str
    label: str


@dataclass(frozen=True)
class CommunityDemo:
    database: Path
    identity: tuple[int, int]
    accounts: dict[int, DemoAccount]
    assets: Path
    teammates_enabled: bool = False
    complete: bool = False


def database_identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino


def verified_demo_database(demo):
    if connection.vendor != "sqlite":
        return False
    try:
        active = Path(connection.settings_dict["NAME"]).resolve(strict=True)
        original = settings.BASE_DIR / "db.sqlite3"
        return (
            active == demo.database
            and demo.identity[1] != 0
            and database_identity(active) == demo.identity
            and (not original.exists() or not active.samefile(original))
        )
    except (OSError, ValueError):
        return False


def demo_runtime(request):
    demo = getattr(settings, "COMMUNITY_DEMO", None)
    if demo is None or not settings.DEBUG or request.META.get("REMOTE_ADDR") not in {"127.0.0.1", "::1"}:
        return None
    if any(name.lower().startswith("x-forwarded-") or name.lower() in {"forwarded", "x-real-ip", "via"}
           for name in request.headers):
        return None
    try:
        host = urlsplit("//" + request.get_host()).hostname
    except (DisallowedHost, ValueError):
        return None
    if host not in {"127.0.0.1", "::1", "localhost"} or not verified_demo_database(demo):
        return None
    return demo


def approved_account(user, demo):
    if demo is None:
        return False
    account = demo.accounts.get(user.pk)
    return bool(user.is_authenticated and user.is_active and account and account.username == user.username)


def demo_viewer(request):
    demo = demo_runtime(request)
    return bool(demo and approved_account(request.user, demo))


def demo_alias(user_id):
    account = settings.COMMUNITY_DEMO.accounts.get(user_id)
    return account.label if account else "Demo participant"


def community_navigation(request):
    demo = demo_runtime(request)
    allowed = approved_account(request.user, demo)
    teammates_allowed = bool(allowed and demo.teammates_enabled)
    return {"community_demo_available": allowed,
            "complete_demo": bool(demo and demo.complete),
            "teammates_local_demo": bool(demo and demo.teammates_enabled),
            "teammates_demo_available": teammates_allowed,
            "teammates_viewer_label": demo.accounts[request.user.pk].label if teammates_allowed else "",
            "community_offline_demo": demo is not None}
