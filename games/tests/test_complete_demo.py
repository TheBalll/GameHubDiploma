from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse
from requests.sessions import Session

from games.community_models import Community, CommunityEvent, CommunityPost
from games.models import FriendRequest, Game, LibraryEntry, Review, SteamOwnedGame
from games.services.community_access import verified_demo_database
from games.services.complete_demo import complete_demo
from games.services.complete_demo_data import ADMIN, MAIN, MODERATOR, OBSERVER, ORGANIZER
from games.services.profile_statistics import profile_statistics
from games.services.teammate_discovery import visible_listings
from games.teammate_models import TeamListing


@contextmanager
def separate_connection():
    # Keep the test runner's SQLite connection (including :memory:) alive and untouched.
    previous = connections["default"]
    temporary = previous.copy()
    connections["default"] = temporary
    try:
        yield
    finally:
        temporary.close()
        connections["default"] = previous


class CompleteDemoTests(SimpleTestCase):
    databases = {"default"}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(separate_connection())
        cls.normal_cookie = settings.SESSION_COOKIE_NAME
        cls.passwords = [token_urlsafe() for _ in range(3)]
        cls.demo = cls.enterClassContext(complete_demo(8000, *cls.passwords))
        cls.people = {account.label: pk for pk, account in cls.demo.accounts.items()}

    def tearDown(self):
        Session.send.assert_not_called()
        super().tearDown()

    def client_for(self, label=MAIN, *, csrf=False):
        client = Client(HTTP_HOST="127.0.0.1:8000", enforce_csrf_checks=csrf)
        user = User.objects.get(pk=self.people[label])
        client.force_login(user)
        return client

    def test_isolated_migrated_relations_and_local_art(self):
        self.assertTrue(verified_demo_database(self.demo))
        self.assertNotEqual(self.normal_cookie, settings.SESSION_COOKIE_NAME)
        self.assertFalse(settings.STEAM_API_KEY or settings.IGDB_CLIENT_SECRET or settings.IGDB_CLIENT_ID)
        executor = MigrationExecutor(connection)
        self.assertFalse(executor.migration_plan(executor.loader.graph.leaf_nodes()))
        with connection.cursor() as cursor:
            self.assertTrue(self.demo.database.samefile(cursor.execute("PRAGMA database_list").fetchone()[2]))
            self.assertEqual(cursor.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertFalse(cursor.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual((User.objects.count(), Game.objects.count(), SteamOwnedGame.objects.count()), (61, 74, 46))
        cities = Community.objects.filter(game__isnull=True)
        self.assertEqual((cities.count(), CommunityPost.objects.count(), CommunityEvent.objects.count()), (8, 36, 8))
        linked = Community.objects.exclude(game=None)
        self.assertEqual(linked.count(), 74)
        self.assertSetEqual(set(linked.values_list("game_id", flat=True)), set(Game.objects.values_list("pk", flat=True)))
        self.assertEqual((TeamListing.objects.count(), visible_listings(self.demo).count()), (46, 38))
        covers = {self.demo.assets / Path(url).name for url in Game.objects.values_list("background_image", flat=True)}
        self.assertEqual(len(covers), Game.objects.count())
        self.assertTrue(all(path.is_file() for path in covers))

    def test_access_identity_csrf_logout_and_session_change(self):
        guest = Client(HTTP_HOST="127.0.0.1:8000", enforce_csrf_checks=True)
        for url in ("/profile/", "/teammates/", "/communities/", "/admin/", "/upcoming/data/", "/library/data/"):
            self.assertEqual(guest.get(url).status_code, 404)
        login = guest.get("/login/")
        self.assertNotContains(login, f'href="{reverse("games_list")}"')
        self.assertNotContains(login, f'href="{reverse("register")}"')
        csrf = guest.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(guest.post("/register/", HTTP_X_CSRFTOKEN=csrf).status_code, 302)
        main = self.demo.accounts[self.people[MAIN]]
        fields = {"username": main.username, "password": self.passwords[0]}
        self.assertEqual(guest.post("/login/", fields).status_code, 403)
        self.assertEqual(guest.post("/login/", fields, HTTP_X_CSRFTOKEN=csrf).status_code, 302)
        self.assertEqual(guest.get("/teammates/").status_code, 200)
        for forbidden in ({"HTTP_VIA": "test"}, {"HTTP_FORWARDED": "test"}, {"HTTP_X_FORWARDED_PROTO": "https"},
                          {"REMOTE_ADDR": "192.0.2.1"}, {"HTTP_HOST": "example.invalid"}):
            self.assertEqual(guest.get("/friends/", **forbidden).status_code, 404)
        with override_settings(DEBUG=False):
            self.assertEqual(guest.get("/communities/").status_code, 404)
        self.assertEqual(guest.post("/steam/sync/").status_code, 403)
        csrf = guest.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(guest.post("/logout/", HTTP_X_CSRFTOKEN=csrf).status_code, 302)
        self.assertEqual(guest.get("/profile/").status_code, 404)
        self.assertTrue(guest.login(username=self.demo.accounts[self.people[OBSERVER]].username, password=self.passwords[0]))
        self.assertEqual(guest.get("/profile/", {"fragment": "statistics"},
                                   HTTP_X_GAMEHUB_ACCOUNT=str(self.people[MAIN])).status_code, 403)

    def test_only_synthetic_accounts_and_fixed_usernames(self):
        self.assertEqual(sum(user.has_usable_password() for user in User.objects.all()), 5)
        client = self.client_for()
        self.assertEqual(client.post("/profile/edit/", {"username": "different"}).status_code, 403)
        self.assertEqual(client.post("/profile/edit/", {
            "username": self.demo.accounts[self.people[MAIN]].username, "bio": "https://example.invalid",
        }).status_code, 400)
        other = User.objects.create_user(username="outside-fixture", password=token_urlsafe())
        try:
            self.assertEqual(client.get("/friends/find/").status_code, 404)
            self.assertEqual(client.get("/teammates/").status_code, 404)
        finally:
            other.delete()
        self.assertEqual(client.get("/friends/find/").status_code, 200)

    def test_navigation_comparisons_and_private_profile(self):
        client = self.client_for()
        for name in ("home", "games_list", "search_results", "my_friends", "library", "steam_settings",
                     "steam_library", "profile", "edit_profile", "upcoming", "community:catalog",
                     "community:all_events", "teammates:discover", "teammates:my_games", "teammates:my_teams",
                     "teammates:my_listings", "teammates:create"):
            response = client.get(reverse(name))
            self.assertContains(response, "Offline demo")
            self.assertIn("no-store", response["Cache-Control"])
            self.assertNotContains(response, "Django Admin")
        self.assertNotContains(client.get(reverse("public_profile", args=[self.people[ORGANIZER]])), "Recent activity")
        self.assertEqual(FriendRequest.objects.filter(status="accepted").count(), 4)
        scores = []
        for label in (ORGANIZER, "Demo Player 02", "Demo Player 03"):
            result = client.get(reverse("compatibility_data", args=[self.people[label]])).json()
            self.assertTrue(result["sufficient_data"])
            self.assertGreater(result["common_games_count"], 0)
            scores.append(result["compatibility_score"])
        self.assertGreater(scores[1], scores[2])
        for label in (OBSERVER, "Demo Player 04"):
            self.assertEqual(client.get(reverse("compatibility_data", args=[self.people[label]])).status_code, 403)

    def test_offline_providers_ranking_sync_and_errors(self):
        client = self.client_for()
        stats = profile_statistics(User.objects.get(pk=self.people[MAIN]))
        self.assertEqual((stats["saved"], stats["steam"], stats["total"]), (20, 26, 34))
        results = client.get("/recommendations/data/").json()
        self.assertEqual(results["mode"], "personalized")
        self.assertFalse(any("IGDB" in (row["reason"] or "") for row in results["items"]))
        self.assertTrue(any(row["match_score"] for row in results["items"]))
        self.assertEqual(len(client.get("/library/data/").json()["games"]), 34)
        self.assertNotContains(client.get("/library/data/"), "https://")
        self.assertNotContains(client.get("/steam/library/"), "steamstatic.com")
        self.assertEqual(client.get("/search/", {"format": "json", "q": "Star Foundry"}).json()["games"][0]["title"],
                         "Star Foundry")
        for mode, total in (("catalog", 11), ("announced", 6)):
            data = client.get("/upcoming/data/", {"mode": mode}).json()
            self.assertEqual(data["total"], total)
            self.assertTrue(all((card["release"]["start"] is None) == (mode == "announced") for card in data["items"]))
            self.assertTrue(all(card["details_action"]["kind"] == "local" for card in data["items"]))
        self.assertEqual(client.get("/upcoming/data/", {"period": "later"}).json()["total"], 3)
        self.assertEqual(client.post("/steam/sync/", {"mode": "auto"}).json()["outcome"], "success")
        self.assertEqual(client.post("/steam/sync/", {"mode": "auto"}).json()["outcome"], "cooldown")
        self.assertEqual(client.post("/steam/sync/enrich/").json()["outcome"], "skipped")
        observer = self.client_for(OBSERVER)
        self.assertEqual(observer.post("/steam/sync/", HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()["outcome"],
                         "unavailable")
        for path in ("/steam/connect/", "/steam/callback/", "/games/import-igdb/1/", "/games/import-steam/1/"):
            self.assertEqual(client.post(path).status_code, 404)

    def test_moderation_and_admin_privileges(self):
        player = self.client_for()
        self.assertEqual(player.get("/admin/").status_code, 302)
        for label, password in ((MODERATOR, self.passwords[1]), (ADMIN, self.passwords[2])):
            username = self.demo.accounts[self.people[label]].username
            staff = Client(HTTP_HOST="127.0.0.1:8000")
            self.assertFalse(staff.login(username=username, password=self.passwords[0]))
            self.assertTrue(staff.login(username=username, password=password))
            self.assertContains(staff.get("/"), "Django Admin")
            for url in ("/admin/", "/admin/games/teamlisting/", "/admin/games/teamreport/", "/admin/games/communitypost/"):
                self.assertEqual(staff.get(url).status_code, 200)
            self.assertEqual(staff.get("/admin/games/game/").status_code, 200 if label == ADMIN else 403)
            self.assertEqual(staff.get("/admin/auth/user/add/").status_code, 403)

    def test_library_review_and_fit_actions_with_owner_checks(self):
        client = self.client_for()
        other = self.client_for(OBSERVER)
        game = Game.objects.get(title="Aster Vale")
        ajax = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        add = reverse("add_to_library", args=[game.pk])
        remove = reverse("remove_from_library", args=[game.pk])
        try:
            for _ in range(2):
                self.assertEqual(client.post(add, **ajax).status_code, 200)
            self.assertEqual(LibraryEntry.objects.filter(game=game).count(), 1)
            self.assertEqual(other.post(remove, **ajax).status_code, 404)
            self.assertEqual(client.post(remove, **ajax).status_code, 200)
            game = Game.objects.get(title="Neon Rapids")
            detail = reverse("game_detail", args=[game.pk])
            self.assertEqual(client.post(detail, {"rating": 8, "comment": "Try the river route."}, **ajax).status_code, 201)
            own = Review.objects.get(user_id=self.people[MAIN], game=game)
            self.assertIn(other.post(reverse("delete_review", args=[own.pk])).status_code, (403, 404))
            self.assertTrue(Review.objects.filter(pk=own.pk).exists())
        finally:
            LibraryEntry.objects.filter(user_id=self.people[MAIN], game__title="Aster Vale").delete()
            Review.objects.filter(user_id=self.people[MAIN], game__title="Neon Rapids").delete()
        team = TeamListing.objects.get(title="First Shift")
        fit = client.post(reverse("teammates:compare_team", args=[team.pk]), {
            "fit-role": "builder", "fit-mode": "co_op", "fit-playstyle": "strategic", "fit-objective": "training",
        })
        self.assertNotIn("builder", fit.url)
        self.assertContains(client.get(fit.url), "Great fit")


class DemoCommandTests(SimpleTestCase):
    def test_port_conflict_before_password_or_provisioning(self):
        command = "games.management.commands.run_gamehub_demo"
        with patch(command + ".DemoServer", side_effect=OSError), patch(command + ".getpass") as prompt:
            with self.assertRaisesMessage(CommandError, "--port 8001"):
                call_command("run_gamehub_demo", stdout=StringIO())
            prompt.assert_not_called()
        with self.assertRaisesMessage(CommandError, "1024"):
            call_command("run_gamehub_demo", port=80)

    def test_password_groups_must_be_distinct(self):
        command = "games.management.commands.run_gamehub_demo"
        with patch(command + ".DemoServer") as server, patch(command + ".getpass", return_value=token_urlsafe()):
            with self.assertRaisesMessage(CommandError, "separate passwords"):
                call_command("run_gamehub_demo", stdout=StringIO())
            server.return_value.server_close.assert_called_once()


class DemoCleanupTests(SimpleTestCase):
    databases = {"default"}

    def test_interrupted_setup_restores_normal_settings_and_database(self):
        cookie = settings.SESSION_COOKIE_NAME
        send = Session.send
        original = connections["default"]
        paths = []

        def stop(demo):
            paths.append(demo.database.parent)
            self.assertTrue(verified_demo_database(demo))
            raise KeyboardInterrupt

        with separate_connection(), patch("games.services.complete_demo.seed_team_discovery", stop):
            name = connection.settings_dict["NAME"]
            with self.assertRaises(KeyboardInterrupt):
                with complete_demo(8000, token_urlsafe(), token_urlsafe(), token_urlsafe()):
                    self.fail("Interrupted seeding should not start a server.")
            self.assertEqual(connection.settings_dict["NAME"], name)
        self.assertIs(connections["default"], original)
        self.assertFalse(paths[0].exists())
        self.assertIsNone(getattr(settings, "COMMUNITY_DEMO", None))
        self.assertEqual(settings.SESSION_COOKIE_NAME, cookie)
        self.assertIs(Session.send, send)
        self.assertNotIn("games.services.complete_demo.DemoBoundary", settings.MIDDLEWARE)
