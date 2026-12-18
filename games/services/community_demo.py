from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex, token_urlsafe
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from requests.exceptions import ConnectionError

from .community_access import CommunityDemo, DemoAccount, database_identity, verified_demo_database
from .community_actions import publish_statistics, write_community
from .game_communities import seed_game_communities
from .community_demo_data import PUBLISHED_CITIES, seed_catalog, seed_communities, seed_discussions, seed_events


def create_accounts(password):
    suffix = token_hex(8)
    player = User.objects.create_user(username=f"demo-player-01-{suffix}", password=password)
    participants = [User(username=f"demo-player-{index:02}-{suffix}") for index in range(2, 58)]
    for participant in participants:
        participant.set_unusable_password()
    players = [player, *User.objects.bulk_create(participants)]
    organizer = User.objects.create_user(username=f"demo-organizer-{suffix}", password=password)
    organizer.user_permissions.add(Permission.objects.get(content_type__app_label="games", codename="add_communityevent"))
    moderator = User.objects.create_superuser(username=f"demo-moderator-{suffix}", password=password)
    observer = User.objects.create_user(username=f"demo-observer-{suffix}", password=password)
    roster = {user.pk: DemoAccount(user.username, f"Demo Player {index:02}") for index, user in enumerate(players, 1)}
    roster.update({
        organizer.pk: DemoAccount(organizer.username, "Demo Organizer"),
        moderator.pk: DemoAccount(moderator.username, "Demo Moderator"),
        observer.pk: DemoAccount(observer.username, "Demo Observer"),
    })
    return players, organizer, roster


@contextmanager
def provision_demo(port, password, *, progress=None, teammates=False, complete=False):
    if not 1024 <= port <= 65535:
        raise ValueError("Choose a local port between 1024 and 65535.")
    tell = progress if progress is not None else lambda message: None
    tell("Creating temporary database...")
    with TemporaryDirectory(prefix="gamehub-communities-") as directory:
        root = Path(directory).resolve(strict=True)
        path = root / "demo.sqlite3"
        with path.open("xb"):
            pass
        assets = root / "assets"
        assets.mkdir()
        demo = CommunityDemo(path, database_identity(path), {}, assets, teammates_enabled=teammates, complete=complete)
        database_settings = connection.settings_dict
        old_name = database_settings["NAME"]
        old_options = database_settings["OPTIONS"]
        if connection.in_atomic_block:
            raise RuntimeError("Start the demo in a separate process outside any active transaction.")
        connection.close()
        if connection.connection is not None:
            raise RuntimeError("Start the demo in a new process with a closed database connection.")
        database_settings["NAME"] = path
        database_settings["OPTIONS"] = {**old_options, "timeout": 0.25}
        cookie_prefix = "gamehub_teammates_demo" if teammates else "gamehub_community_demo"
        if complete:
            cookie_prefix = f"gamehub_demo_{token_hex(8)}"
        try:
            with override_settings(
                COMMUNITY_DEMO=demo, DEBUG=True, ALLOWED_HOSTS=["127.0.0.1", "localhost", "[::1]"],
                SECRET_KEY=token_urlsafe(48), SECRET_KEY_FALLBACKS=[], SESSION_COOKIE_NAME=f"{cookie_prefix}_session",
                CSRF_COOKIE_NAME=f"{cookie_prefix}_csrf",
                CSRF_TRUSTED_ORIGINS=[], COMPATIBILITY_DEMO_USER_IDS=frozenset(), MEDIA_ROOT=root / "media",
                CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
                        "steam_catalog_checks": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
            ), patch("requests.sessions.Session.send", side_effect=ConnectionError("External HTTP is disabled in this demo.")):
                if not verified_demo_database(demo):
                    raise RuntimeError("The temporary demo database could not be verified.")
                with connection.cursor() as cursor:
                    opened = cursor.execute("PRAGMA database_list").fetchone()[2]
                    if not opened or not path.samefile(opened):
                        raise RuntimeError("The active SQLite connection does not match the demo database.")
                tell("Applying migrations...")
                call_command("migrate", interactive=False, verbosity=0)
                tell("Creating synthetic accounts...")
                players, organizer, roster = create_accounts(password)
                demo.accounts.update(roster)
                tell("Seeding games and communities...")
                if complete and getattr(settings, "PRESENTATION_CHILD", False):
                    from .presentation_catalog import seed_presentation
                    seed_presentation(demo, players, organizer)
                    seed_game_communities(demo)
                    yield demo
                    return
                games = seed_catalog(assets, port, teammates=teammates)
                communities, members = seed_communities(assets, players, games)
                seed_discussions(players, games, communities, members)
                seed_events(games, communities, organizer)
                tell("Publishing community statistics...")
                for city in PUBLISHED_CITIES:
                    write_community(lambda: publish_statistics(communities[city]))
                if not complete:
                    seed_game_communities(demo)
                tell("Preparing demonstration server...")
                yield demo
        finally:
            connection.close()
            database_settings["NAME"] = old_name
            database_settings["OPTIONS"] = old_options
