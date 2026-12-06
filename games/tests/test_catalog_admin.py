from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from games.models import Game, LibraryEntry, Review, SteamAccount, SteamOwnedGame
from games.services.catalog_identity import write_catalog
from games.services.game_import import import_game_from_steam

from .test_catalog_identity import confirmed, steam_payload


def game_fields(**overrides):
    return {
        "title": "New catalog game", "description": "Description", "genre": "Adventure", "release_year": 2020,
        "developer": "Studio", "igdb_id": "", "steam_id": "", "background_image": "", "_save": "Save", **overrides,
    }


class CatalogAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("catalog-admin")

    def setUp(self):
        self.client.force_login(self.admin)
        patcher = patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP request"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_create_rejects_canonical_duplicates_from_either_source(self):
        url = reverse("admin:games_game_add")
        Game.objects.create(title="Steam record", steam_id=801, release_year=2020)
        Game.objects.create(title="IGDB record", igdb_id=702, release_year=2020)
        confirmed(801, 701)
        confirmed(802, 702)
        for field in ({"igdb_id": 701}, {"steam_id": 802}):
            with self.subTest(field=field):
                response = self.client.post(url, game_fields(**field))
                self.assertEqual(response.status_code, 200)
                self.assertIn("Another catalog record already represents",
                              str(response.context["adminform"].form.non_field_errors()))
        self.assertCountEqual(Game.objects.values_list("igdb_id", "steam_id"), [(None, 801), (702, None)])

    def test_edit_rejects_conflicting_identifiers_and_preserves_user_dependencies(self):
        game = Game.objects.create(title="Saved game", igdb_id=701, release_year=2020)
        other = Game.objects.create(title="Other game", igdb_id=702, release_year=2020)
        confirmed(802, 702)
        account = SteamAccount.objects.create(user=self.admin, steam_id="123")
        owned = SteamOwnedGame.objects.create(steam_account=account, steam_app_id=802, game=other,
                                             name=other.title, playtime_minutes=80)
        entry = LibraryEntry.objects.create(user=self.admin, game=game, status="playing")
        review = Review.objects.create(user=self.admin, game=game, rating=9, comment="Review")
        url = reverse("admin:games_game_change", args=[game.pk])
        response = self.client.post(url, game_fields(igdb_id=701, steam_id=802))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["adminform"].form.non_field_errors())
        response = self.client.post(url, game_fields(igdb_id=702))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["adminform"].form.non_field_errors())
        for row in (game, entry, review, owned):
            row.refresh_from_db()
        self.assertEqual((game.title, game.igdb_id, game.steam_id), ("Saved game", 701, None))
        self.assertEqual((entry.game_id, entry.status, review.game_id, review.rating), (game.pk, "playing", game.pk, 9))
        self.assertEqual((owned.game_id, owned.playtime_minutes), (other.pk, 80))

    def test_title_edit_accepts_unchanged_exact_ids_even_without_current_evidence(self):
        game = Game.objects.create(title="Imported game", igdb_id=701, steam_id=801, release_year=2020)
        change = self.client.post(reverse("admin:games_game_change", args=[game.pk]),
                                  game_fields(igdb_id=701, steam_id=801, title="Edited catalog title"))
        self.assertEqual(change.status_code, 302)
        game.refresh_from_db()
        self.assertEqual((game.title, game.igdb_id, game.steam_id), ("Edited catalog title", 701, 801))

    def test_admin_can_create_new_games_and_link_confirmed_pair_on_its_own_record(self):
        add = reverse("admin:games_game_add")
        self.assertEqual(self.client.post(add, game_fields(igdb_id=701)).status_code, 302)
        self.assertEqual(self.client.post(add, game_fields(title="Local game")).status_code, 302)
        game = Game.objects.get(igdb_id=701)
        change = reverse("admin:games_game_change", args=[game.pk])
        confirmed(801, 701, full_game=False)
        self.assertEqual(self.client.post(change, game_fields(igdb_id=701, steam_id=801)).status_code, 200)
        game.refresh_from_db()
        self.assertIsNone(game.steam_id)
        confirmed(802, 702)
        self.assertEqual(self.client.post(add, game_fields(igdb_id=702, steam_id=802)).status_code, 302)
        confirmed(803, 703)
        self.assertEqual(self.client.post(add, game_fields(igdb_id=703)).status_code, 302)
        self.assertEqual(
            self.client.post(reverse("admin:games_game_change", args=[Game.objects.get(igdb_id=703).pk]),
                             game_fields(igdb_id=703, steam_id=803)).status_code,
            302,
        )
        self.assertCountEqual(Game.objects.values_list("igdb_id", "steam_id"),
                              [(701, None), (None, None), (702, 802), (703, 803)])

    def test_stale_form_cannot_clear_an_identifier_attached_by_an_import(self):
        game = Game.objects.create(title="Existing", igdb_id=701, release_year=2020)
        confirmed(801, 701)
        change = reverse("admin:games_game_change", args=[game.pk])
        self.assertContains(self.client.get(change), 'name="initial-steam_id"')
        self.assertEqual(import_game_from_steam(801), (game, False))
        stale = self.client.post(change, game_fields(igdb_id=701, **{"initial-igdb_id": 701, "initial-steam_id": ""}))
        self.assertEqual(stale.status_code, 200)
        self.assertIn("This identifier changed", str(stale.context["adminform"].form.errors["steam_id"]))
        game.refresh_from_db()
        self.assertEqual((game.title, game.steam_id), ("Existing", 801))

    def test_admin_preserves_change_permission_and_csrf_checks(self):
        viewer = get_user_model().objects.create_user("game-viewer", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(content_type__app_label="games", codename="view_game"))
        game = Game.objects.create(title="Existing", release_year=2020)
        url = reverse("admin:games_game_change", args=[game.pk])
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, game_fields()).status_code, 403)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.admin)
        self.assertEqual(csrf.post(url, game_fields()).status_code, 403)
        game.refresh_from_db()
        self.assertEqual(game.title, "Existing")


class ConcurrentCatalogAdminTests(TransactionTestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("parallel-admin")
        confirmed(801, 701)
        self.url = reverse("admin:games_game_add")

    def logged_in_client(self):
        client = Client()
        client.force_login(self.admin)
        return client

    def run_post(self, client, fields):
        try:
            return client.post(self.url, fields).status_code
        finally:
            connections.close_all()

    def test_two_admin_requests_recheck_identity_on_separate_sqlite_connections(self):
        first, second = self.logged_in_client(), self.logged_in_client()
        ready = Barrier(2, timeout=5)
        connection_ids = []

        def lock_after_both_arrive(operation):
            db = connections["default"]
            db.ensure_connection()
            connection_ids.append(id(db.connection))
            ready.wait()
            return write_catalog(operation)

        with patch("games.admin.write_catalog", side_effect=lock_after_both_arrive), ThreadPoolExecutor(2) as pool:
            igdb = pool.submit(self.run_post, first, game_fields(igdb_id=701))
            steam = pool.submit(self.run_post, second, game_fields(steam_id=801))
            self.assertCountEqual((igdb.result(timeout=10), steam.result(timeout=10)), (302, 200))
        self.assertEqual(len(set(connection_ids)), 2)
        self.assertEqual(Game.objects.count(), 1)

    def test_admin_and_steam_import_serialize_when_admin_saves_during_store_fetch(self):
        client = self.logged_in_client()
        fetching = Event()
        admin_saved = Event()
        connection_ids = []

        def fetch(app_id):
            db = connections["default"]
            self.assertFalse(db.in_atomic_block)
            connection_ids.append(id(db.connection))
            fetching.set()
            self.assertTrue(admin_saved.wait(timeout=5))
            return steam_payload(app_id)

        def worker():
            try:
                return import_game_from_steam(801)
            finally:
                connections.close_all()

        def admin_write(operation):
            connection_ids.append(id(connections["default"].connection))
            return write_catalog(operation)

        with (
            patch("games.services.game_import.get_steam_game_by_id", side_effect=fetch),
            patch("games.admin.write_catalog", side_effect=admin_write),
            ThreadPoolExecutor(2) as pool,
        ):
            steam = pool.submit(worker)
            self.assertTrue(fetching.wait(timeout=5))
            try:
                admin = pool.submit(self.run_post, client, game_fields(igdb_id=701))
                self.assertEqual(admin.result(timeout=10), 302)
            finally:
                admin_saved.set()
            game, created = steam.result(timeout=10)
        self.assertEqual(len(set(connection_ids)), 2)
        self.assertFalse(created)
        self.assertEqual(list(Game.objects.values_list("pk", "igdb_id", "steam_id")), [(game.pk, 701, 801)])

    def test_admin_rechecks_when_import_saves_before_admin_acquires_write_lock(self):
        client = self.logged_in_client()
        admin_ready = Event()
        import_done = Event()

        def wait_for_import(operation):
            self.assertFalse(connections["default"].in_atomic_block)
            admin_ready.set()
            self.assertTrue(import_done.wait(timeout=5))
            return write_catalog(operation)

        with (
            patch("games.admin.write_catalog", side_effect=wait_for_import),
            patch("games.services.game_import.get_steam_game_by_id", side_effect=steam_payload),
            ThreadPoolExecutor(1) as pool,
        ):
            admin = pool.submit(self.run_post, client, game_fields(igdb_id=701))
            try:
                self.assertTrue(admin_ready.wait(timeout=5))
                game, created = import_game_from_steam(801)
                self.assertTrue(created)
            finally:
                import_done.set()
            self.assertEqual(admin.result(timeout=10), 200)
        self.assertEqual(list(Game.objects.values_list("pk", "igdb_id", "steam_id")), [(game.pk, 701, 801)])
