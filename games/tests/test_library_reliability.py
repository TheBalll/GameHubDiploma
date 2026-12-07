import sqlite3
from contextlib import closing
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import signing
from django.db import OperationalError, connection
from django.test import TransactionTestCase
from django.urls import reverse

from games.models import Game, LibraryEntry, SteamAccount
from games.recommendation_views import ADD_TOKEN_SALT as RECOMMENDATION_SALT
from games.recommendation_views import DETAIL_TOKEN_SALT
from games.upcoming_views import ADD_TOKEN_SALT as UPCOMING_SALT


AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}


class LibraryWriteContentionTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="library-lock-owner")
        self.game = Game.objects.create(title="Reliability Game", steam_id=700, igdb_id=1700, release_year=2020)
        self.account = SteamAccount.objects.create(user=self.user, steam_id="76561198000001001")
        self.owned = self.account.owned_games.create(steam_app_id=self.game.steam_id, name=self.game.title)
        self.client.force_login(self.user)

    def test_locked_add_routes_exhaust_retries_then_retry_without_duplicates(self):
        rec = signing.dumps([self.user.pk, self.game.igdb_id, []], salt=RECOMMENDATION_SALT)
        upcoming = signing.dumps([self.user.pk, self.game.igdb_id], salt=UPCOMING_SALT)
        requests = (
            (reverse("add_steam_game_to_library", args=[700]), {}),
            (reverse("add_to_library", args=[self.game.pk]), {}),
            (reverse("add_recommended_igdb_game", args=[1700]), {"token": rec}),
            (reverse("add_upcoming_igdb_game", args=[1700]), {"token": upcoming}),
        )
        with closing(sqlite3.connect(connection.settings_dict["NAME"], uri=True, isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            try:
                for url, data in requests:
                    with self.subTest(url=url), patch("games.services.catalog_identity.sleep") as retries:
                        blocked = self.client.post(url, data, **AJAX)
                        self.assertEqual(blocked.status_code, 503)
                        self.assertEqual(blocked.headers["Retry-After"], "1")
                        self.assertEqual(retries.call_count, 3)
            finally:
                other.execute("ROLLBACK")
        self.owned.refresh_from_db()
        self.assertIsNone(self.owned.game_id)
        self.assertFalse(LibraryEntry.objects.exists())

        for url, data in requests:
            self.assertEqual(self.client.post(url, data, **AJAX).status_code, 200)
        entry = LibraryEntry.objects.get()
        entry.status = "completed"
        entry.save(update_fields=["status"])
        self.assertEqual(self.client.post(requests[0][0], **AJAX).status_code, 200)
        self.assertEqual(LibraryEntry.objects.values_list("status", "added_at").get(), ("completed", entry.added_at))

    def test_unrelated_operational_error_remains_an_internal_error(self):
        with patch("games.views.add_catalog_game", side_effect=OperationalError("synthetic storage defect")):
            with self.assertRaisesMessage(OperationalError, "synthetic storage defect"):
                self.client.post(reverse("add_to_library", args=[self.game.pk]), **AJAX)

    def test_preview_add_retries_safely_after_real_sqlite_lock(self):
        igdb_id = 1701
        ticket = signing.dumps([self.user.pk, igdb_id, []], salt=DETAIL_TOKEN_SALT)
        url = reverse("recommended_igdb_details", args=[igdb_id], query={"ticket": ticket})
        with patch("games.recommendation_views.recommendation_game_details", return_value={"title": "Preview"}):
            preview = self.client.get(url)
        action = preview.context["recommendation_add_url"]
        data = {"token": preview.context["recommendation_add_token"]}
        game = Game.objects.create(igdb_id=igdb_id, title="Imported meanwhile", release_year=2020)

        with closing(sqlite3.connect(connection.settings_dict["NAME"], uri=True, isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            try:
                with patch("games.services.catalog_identity.sleep"):
                    blocked = self.client.post(action, data, **AJAX)
                self.assertEqual(blocked.status_code, 503)
                self.assertEqual(blocked["Retry-After"], "1")
            finally:
                other.execute("ROLLBACK")

        self.assertFalse(LibraryEntry.objects.exists())
        self.assertEqual(self.client.post(action, data, **AJAX).json()["details_url"],
                         reverse("game_detail", args=[game.pk]))
        self.assertEqual(LibraryEntry.objects.filter(user=self.user, game=game).count(), 1)

    def test_status_edit_cannot_recreate_an_entry_removed_before_write(self):
        entry = LibraryEntry.objects.create(user=self.user, game=self.game)
        from games.services.catalog_identity import write_catalog

        def delayed(operation):
            LibraryEntry.objects.filter(pk=entry.pk).delete()
            return write_catalog(operation)

        with patch("games.views.write_catalog", side_effect=delayed):
            result = self.client.post(reverse("edit_library_entry", args=[self.game.pk]), {"status": "playing"}, **AJAX)
        self.assertEqual(result.status_code, 404)
        self.assertFalse(LibraryEntry.objects.exists())
