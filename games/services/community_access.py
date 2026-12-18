import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.db import connection
from django.urls import get_script_prefix


ASSET_PATH = re.compile(r"\A/games-demo-assets/[a-z0-9-]+\.png\Z")


def asset_path(url):
    if getattr(settings, "PRESENTATION_CHILD", False) and url in getattr(settings, "PRESENTATION_COVERS", ()):
        return url
    try:
        parts = urlsplit(url or "")
        if parts.hostname not in {None, "127.0.0.1", "::1", "localhost"}:
            return ""
        if not ASSET_PATH.fullmatch(parts.path):
            return ""
        return get_script_prefix().rstrip("/") + parts.path if getattr(settings, "PRESENTATION_CHILD", False) else parts.path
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


def local_request(request):
    if not settings.DEBUG or request.META.get("REMOTE_ADDR") not in {"127.0.0.1", "::1"}:
        return False
    if any(name.lower().startswith("x-forwarded-") or name.lower() in {"forwarded", "x-real-ip", "via"}
           for name in request.headers):
        return False
    try:
        host = urlsplit("//" + request.get_host()).hostname
    except (DisallowedHost, ValueError):
        return False
    return host in {"127.0.0.1", "::1", "localhost"}


def presentation_allowed(request):
    return bool(settings.GAMEHUB_PRESENTATION and not getattr(settings, "COMMUNITY_DEMO", None)
                and local_request(request) and request.user.is_authenticated and request.user.is_active
                and request.session.session_key)


def demo_runtime(request):
    demo = getattr(settings, "COMMUNITY_DEMO", None)
    if demo is None or not local_request(request) or not verified_demo_database(demo):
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


def local_game_access(request):
    return bool(not settings.GAMEHUB_PRESENTATION and not getattr(settings, "COMMUNITY_DEMO", None)
                and local_request(request) and request.user.is_authenticated and request.user.is_active
                and request.session.session_key)


def community_navigation(request):
    demo = demo_runtime(request)
    allowed = approved_account(request.user, demo)
    teammates_allowed = bool(allowed and demo.teammates_enabled)
    return {"local_game_access": local_game_access(request), "community_demo_available": allowed,
            "presentation_available": presentation_allowed(request),
            "presentation_layout": "games/presentation/fragment.html" if getattr(settings, "PRESENTATION_CHILD", False) else "",
            "presentation_readonly": getattr(settings, "PRESENTATION_READONLY", False),
            "complete_demo": bool(demo and demo.complete),
            "teammates_local_demo": bool(demo and demo.teammates_enabled),
            "teammates_demo_available": teammates_allowed,
            "teammates_viewer_label": demo.accounts[request.user.pk].label if teammates_allowed else "",
            "community_offline_demo": demo is not None}
