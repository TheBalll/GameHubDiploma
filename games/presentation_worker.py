"""Render synthetic requests in a separate process with no listening socket."""

import os
import re
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory


def _read_only(sender, connection, **kwargs):
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA query_only = ON")
        if cursor.execute("PRAGMA query_only").fetchone() != (1,):
            raise RuntimeError("Read-only mode unavailable.")


def _render(client, message, sandbox):
    from django.conf import settings
    from django.urls import Resolver404, resolve

    path = "/" + message["page"]
    try:
        route = resolve(path)
    except Resolver404:
        return 404, "", ""
    if route.namespace not in {"community", "teammates"} and route.url_name not in {
        "presentation_players", "public_profile", "compatibility_details", "compatibility_data",
        "community_demo_asset", "game_detail",
    }:
        return 404, "", ""
    if not sandbox:
        if message["method"] == "POST" and route.view_name not in {
            "teammates:compare", "teammates:compare_mine", "teammates:compare_team",
        }:
            return 405, "", ""
        if route.view_name in {"teammates:edit", "teammates:create", "teammates:manage",
                              "community:edit_post", "community:edit_comment", "community:contributions",
                              "community:interests"}:
            return 404, "", ""

    headers = {"Accept": "application/json" if message["json"] else "text/html"}
    if message["fragment"]:
        headers["X-Community-Fragment" if route.namespace == "community" else "X-Teammates-Fragment"] = "1"
    if message["account"] and route.url_name == "compatibility_data":
        headers["X-GameHub-Account"] = message["account"]
    if message["method"] == "POST":
        headers["X-CSRFToken"] = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(path, message["form"], headers=headers)
    else:
        response = client.get(path, message["query"], headers=headers)
    status = response.status_code
    if status == 302:
        return status, "redirect", response.url
    if status >= 500 or status in (403, 404, 405):
        return status, "", ""
    if response.streaming:
        if response["Content-Type"] != "image/png":
            return 404, "", ""
        return status, "image/png", b"".join(response.streaming_content)
    if response["Content-Type"] == "application/json":
        if route.url_name == "compatibility_data" and status == 200:
            from django.http import JsonResponse
            from .services.community_access import asset_path
            data = response.json()
            for game in data["common_games"]:
                game["cover_url"] = asset_path(game["cover_url"])
            return status, "application/json", JsonResponse(data).content
        return status, "application/json", response.content
    # The browser only sees a token issued by the outer Django application.
    html = re.sub(r'name="csrfmiddlewaretoken" value="[a-zA-Z0-9]+"',
                  'name="csrfmiddlewaretoken" value=""', response.content.decode())
    return status, "html", html


def serve(channel, sandbox, sample):
    # Spawned from runserver. Configure a blank database before importing Django models.
    with channel, TemporaryDirectory(prefix="gamehub-presentation-") as directory:
        blank = Path(directory) / "empty.sqlite3"
        blank.touch()
        os.environ.update(GAMEHUB_SQLITE_PATH=str(blank), GAMEHUB_PRESENTATION="0",
                          DJANGO_SETTINGS_MODULE="config.settings", DJANGO_SECRET_KEY=token_urlsafe(48),
                          IGDB_CLIENT_ID="", IGDB_CLIENT_SECRET="", STEAM_API_KEY="")
        import django
        django.setup()
        from django.conf import settings
        from django.db import connection
        from django.db.backends.signals import connection_created
        from django.test import Client, override_settings
        from django.urls import set_script_prefix

        from .services.complete_demo import complete_demo
        from .services.complete_demo_data import MAIN


        if Path(connection.settings_dict["NAME"]) != blank:
            raise RuntimeError("Expected a separate presentation process.")
        password = token_urlsafe(32)
        with override_settings(
            PRESENTATION_CHILD=True, PRESENTATION_READONLY=not sandbox, ROOT_URLCONF="games.presentation_urls",
            PRESENTATION_CATALOG=sample, PRESENTATION_COVERS={row["background_image"] for row in sample[0]},
            STATIC_URL="/static/",
        ), complete_demo(8000, password, token_urlsafe(32), token_urlsafe(32)) as demo:
            if sandbox:
                # The roster has one browser actor. All later listings belong to its private exercise.
                from .teammate_models import TeamListing
                settings.PRESENTATION_SEEDED_TEAMS = frozenset(TeamListing.objects.values_list("pk", flat=True))
            client = Client(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1")
            name = next(a.username for a in demo.accounts.values() if a.label == MAIN)
            client.get("/login/")
            result = client.post("/login/", {"username": name, "password": password},
                                 HTTP_X_CSRFTOKEN=client.cookies[settings.CSRF_COOKIE_NAME].value)
            if result.status_code != 302 or not client.session.get("_auth_user_id"):
                raise RuntimeError("Synthetic sign-in failed.")
            del password, result
            set_script_prefix("/sandbox/" if sandbox else "/demo/")
            if not sandbox:
                connection_created.connect(_read_only)
                _read_only(None, connection)
            try:
                while channel.poll(30 * 60):
                    message = channel.recv()
                    channel.send(_render(client, message, sandbox))
            except (EOFError, BrokenPipeError, KeyboardInterrupt):
                pass
            finally:
                connection_created.disconnect(_read_only)
