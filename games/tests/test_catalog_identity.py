from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier, Lock
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from games.models import Game, IgdbGameMetadata, LibraryEntry, Review, SteamAccount, SteamIgdbIdentity, SteamOwnedGame
from games.models import SteamProduct
from games.services.catalog_identity import CatalogConflict
from games.services.catalog_merge import CatalogMerge, merge_catalog_games
from games.services.game_import import igdb_game_defaults, import_game_from_igdb, import_game_from_steam, import_igdb_batch
from games.services.metadata_enrichment import _save_identities, enrich_steam_metadata
from games.services.steam_igdb_mapping import SteamIgdbMatch
from games.services.steam_products import save_steam_product


def confirmed(app_id, igdb_id, *, checked_at=None, full_game=True):
    metadata, _ = IgdbGameMetadata.objects.get_or_create(igdb_id=igdb_id)
    if full_game:
        save_steam_product(app_id, "game", SteamProduct.Source.CATALOG, timezone.now())
    return SteamIgdbIdentity.objects.create(
        steam_app_id=app_id, metadata=metadata, status="matched", last_checked=checked_at or timezone.now(),
    )


def igdb_payload(igdb_id):
    return {"id": igdb_id, "name": f"IGDB fixture {igdb_id}", "first_release_date": 1600000000, "themes": [61]}


def steam_payload(app_id):
    return {"steam_appid": app_id, "name": f"Steam fixture {app_id}", "type": "game"}


class CatalogImportTests(TestCase):
    @patch("games.services.game_import.get_game_by_id", side_effect=igdb_payload)
    def test_repeat_single_igdb_import_does_not_refetch_or_create(self, fetch):
        first, created = import_game_from_igdb(701)
        self.assertTrue(created)
        with CaptureQueriesContext(connection) as repeat_queries:
            self.assertEqual(import_game_from_igdb(701), (first, False))
        self.assertEqual(len(repeat_queries), 1)
        self.assertEqual(Game.objects.count(), 1)
        fetch.assert_called_once_with(701)

    @patch("games.services.game_import.get_steam_game_by_id")
    def test_repeat_same_steam_app_reuses_exact_game_and_never_uses_title_alone(self, fetch):
        nearby = Game.objects.create(title=steam_payload(801)["name"], genre="Action",
                                     release_year=2020, developer="Studio", igdb_id=701)
        fetch.return_value = dict(steam_payload(801), release_date={"date": "2020"}, developers=["Studio"])
        game, created = import_game_from_steam(801)
        self.assertTrue(created)
        self.assertNotEqual(game.pk, nearby.pk)
        self.assertEqual(import_game_from_steam(801), (game, False))
        nearby.refresh_from_db()
        self.assertIsNone(nearby.steam_id)
        fetch.assert_called_once_with(801)

    @patch("games.services.game_import.get_steam_game_by_id", side_effect=steam_payload)
    @patch("games.services.game_import.get_game_by_id", side_effect=igdb_payload)
    def test_confirmed_identity_reuses_the_first_record_in_both_source_orders(self, igdb, steam):
        confirmed(801, 701)
        confirmed(802, 702)
        steam_first, _ = import_game_from_steam(801)
        self.assertEqual(import_game_from_igdb(701), (steam_first, False))
        igdb_first, _ = import_game_from_igdb(702)
        self.assertEqual(import_game_from_steam(802), (igdb_first, False))
        for game, igdb_id, app_id in ((steam_first, 701, 801), (igdb_first, 702, 802)):
            game.refresh_from_db()
            self.assertEqual((game.igdb_id, game.steam_id), (igdb_id, app_id))
        self.assertEqual(Game.objects.count(), 2)
        steam.assert_called_once_with(801)
        igdb.assert_called_once_with(702)

    @patch("games.services.game_import.get_steam_game_by_id", side_effect=steam_payload)
    @patch("games.services.game_import.get_game_by_id", side_effect=igdb_payload)
    def test_late_mapping_reuses_existing_alias_but_reports_preexisting_duplicates(self, igdb, steam):
        app, old_alias = 801, import_game_from_steam(801)[0]
        confirmed(app, 701)
        self.assertEqual(import_game_from_igdb(701), (old_alias, False))
        igdb.assert_not_called()
        old_alias.refresh_from_db()
        self.assertEqual(old_alias.igdb_id, 701)

        direct, _ = import_game_from_igdb(702)
        alias, _ = import_game_from_steam(802)
        user = get_user_model().objects.create_user("mapping-player")
        account = SteamAccount.objects.create(user=user, steam_id="123")
        SteamOwnedGame.objects.create(steam_account=account, steam_app_id=802, game=alias, name=alias.title)
        with patch("games.services.metadata_enrichment.SteamIgdbMapper.resolve", return_value={
            802: SteamIgdbMatch("matched", (702,)),
        }), patch("games.services.metadata_enrichment._fetch_metadata", return_value=({702: {"genres": [1]}}, set(), [])):
            summary = enrich_steam_metadata()
        self.assertTrue(any("Multiple catalog records" in issue.reason for issue in summary.issues))
        self.assertEqual(set(Game.objects.values_list("pk", flat=True)), {old_alias.pk, direct.pk, alias.pk})
        with self.assertRaises(CatalogConflict):
            import_game_from_igdb(702)

    @patch("games.services.game_import.get_steam_game_by_id")
    @patch("games.services.game_import.get_game_by_id")
    def test_inconsistent_or_ambiguous_mappings_do_not_create_games(self, igdb, steam):
        record = Game.objects.create(title="Different direct identity", igdb_id=701, steam_id=801, release_year=2020)
        confirmed(801, 702)
        SteamIgdbIdentity.objects.create(steam_app_id=802, status="ambiguous", candidate_igdb_ids=[703, 704],
                                         last_checked=timezone.now())
        with self.assertRaises(CatalogConflict):
            import_game_from_igdb(702)
        self.assertEqual(import_game_from_steam(801), (record, False))
        with self.assertRaises(CatalogConflict):
            import_game_from_steam(802)
        self.assertEqual(list(Game.objects.values_list("pk", flat=True)), [record.pk])
        Game.objects.create(title="Unresolved Steam app", steam_id=802, release_year=2020)
        with self.assertRaises(CatalogConflict):
            import_game_from_igdb(703)
        igdb.assert_not_called()
        steam.assert_not_called()

    @patch("games.services.game_import.get_steam_game_by_id", side_effect=steam_payload)
    def test_non_game_products_never_attach_to_igdb_only_base_games(self, fetch):
        for index, kind in enumerate(("demo", "dlc", "software", "tool"), 1):
            app_id, igdb_id = 800 + index, 700 + index
            base = Game.objects.create(title="Base game", igdb_id=igdb_id, release_year=2020)
            confirmed(app_id, igdb_id, full_game=False)
            save_steam_product(app_id, kind, SteamProduct.Source.CLIENT, timezone.now())
            imported, created = import_game_from_steam(app_id)
            self.assertTrue(created)
            self.assertEqual((imported.igdb_id, imported.steam_id), (None, app_id))
            self.assertNotEqual(imported.pk, base.pk)
            base.refresh_from_db()
            self.assertIsNone(base.steam_id)
        self.assertEqual(fetch.call_count, 4)

    @patch("games.services.game_import.get_steam_game_by_id", side_effect=steam_payload)
    def test_expired_mapping_or_weak_product_evidence_only_allows_exact_app_import(self, fetch):
        now = timezone.now()
        for index, case in enumerate(("old mapping", "missing", "unknown", "old product", "invalid store game"), 1):
            with self.subTest(case=case):
                app_id, igdb_id = 810 + index, 710 + index
                direct = Game.objects.create(title="IGDB record", igdb_id=igdb_id, release_year=2020)
                confirmed(app_id, igdb_id, full_game=case == "old mapping",
                          checked_at=now - timedelta(days=61) if case == "old mapping" else now)
                if case == "unknown":
                    save_steam_product(app_id, "game", SteamProduct.Source.STORE, now)
                if case == "old product":
                    save_steam_product(app_id, "game", SteamProduct.Source.CLIENT, now - timedelta(days=31))
                if case == "invalid store game":
                    SteamProduct.objects.create(steam_app_id=app_id, product_type=SteamProduct.Type.GAME,
                                                source=SteamProduct.Source.STORE, source_type="game", type_checked_at=now)
                imported, created = import_game_from_steam(app_id)
                self.assertTrue(created)
                self.assertEqual((imported.igdb_id, imported.steam_id), (None, app_id))
                with self.assertNumQueries(1):
                    self.assertEqual(import_game_from_steam(app_id), (imported, False))
                direct.refresh_from_db()
                self.assertIsNone(direct.steam_id)
        self.assertEqual(fetch.call_count, 5)

    @patch("games.services.game_import.get_game_by_id")
    def test_unverified_steam_alias_is_not_linked_by_single_or_batch_igdb_import(self, fetch):
        for index, case in enumerate(("expired", "missing", "unknown", "expired type"), 1):
            with self.subTest(case=case):
                app_id, igdb_id = 810 + index, 710 + index
                alias = Game.objects.create(title="Previously imported Steam record", steam_id=app_id, release_year=2020)
                checked_at = timezone.now() - timedelta(days=61) if case == "expired" else timezone.now()
                confirmed(app_id, igdb_id, checked_at=checked_at, full_game=case == "expired")
                if case == "unknown":
                    save_steam_product(app_id, "game", SteamProduct.Source.STORE, checked_at)
                if case == "expired type":
                    save_steam_product(app_id, "game", SteamProduct.Source.CATALOG, checked_at - timedelta(days=31))
                with self.assertRaises(CatalogConflict):
                    import_game_from_igdb(igdb_id)
                created, linked, accepted, conflicts = import_igdb_batch({igdb_id: igdb_game_defaults(igdb_payload(igdb_id))})
                self.assertEqual((created, linked, accepted, set(conflicts)), (0, 0, set(), {igdb_id}))
                alias.refresh_from_db()
                self.assertIsNone(alias.igdb_id)
        fetch.assert_not_called()

    @patch("games.services.game_import.get_steam_game_by_id")
    def test_two_current_mappings_cannot_claim_igdb_record_in_either_order(self, fetch):
        for igdb_id, app_ids in ((701, (801, 802)), (702, (804, 803))):
            with self.subTest(import_order=app_ids):
                direct = Game.objects.create(title="IGDB record", igdb_id=igdb_id, release_year=2020)
                for app_id in app_ids:
                    confirmed(app_id, igdb_id)
                for app_id in app_ids:
                    with self.assertRaisesMessage(CatalogConflict, "Multiple possible Steam AppIDs"):
                        import_game_from_steam(app_id)
                direct.refresh_from_db()
                self.assertIsNone(direct.steam_id)
        fetch.assert_not_called()

    @patch("games.services.game_import.get_steam_game_by_id")
    def test_reverse_mapping_keeps_unresolved_expired_and_unclassified_candidates(self, fetch):
        now = timezone.now()
        for index, case in enumerate(("expired match", "unknown", "ambiguous", "conflict", "expired demo"), 1):
            with self.subTest(case=case):
                app_id, alternative, igdb_id = 2 * index + 800, 2 * index + 801, 700 + index
                direct = Game.objects.create(title="IGDB record", igdb_id=igdb_id, release_year=2020)
                confirmed(app_id, igdb_id)
                if case in ("ambiguous", "conflict"):
                    ids = [igdb_id, 999] if case == "ambiguous" else [igdb_id]
                    SteamIgdbIdentity.objects.create(steam_app_id=alternative, status=case, candidate_igdb_ids=ids,
                                                     last_checked=now - timedelta(days=61))
                else:
                    checked_at = now - timedelta(days=61) if case == "expired match" else now
                    confirmed(alternative, igdb_id, checked_at=checked_at, full_game=case == "expired match")
                    if case == "unknown":
                        save_steam_product(alternative, "game", SteamProduct.Source.STORE, now)
                    if case == "expired demo":
                        save_steam_product(alternative, "demo", SteamProduct.Source.STORE, now - timedelta(days=31))
                with self.assertRaisesMessage(CatalogConflict, "Multiple possible Steam AppIDs"):
                    import_game_from_steam(app_id)
                direct.refresh_from_db()
                self.assertIsNone(direct.steam_id)
        fetch.assert_not_called()

    @patch("games.services.game_import.get_steam_game_by_id", side_effect=steam_payload)
    def test_conflict_preserves_existing_exact_pair_and_user_data(self, fetch):
        direct = Game.objects.create(title="Established", igdb_id=701, steam_id=801, release_year=2020)
        confirmed(801, 701)
        confirmed(802, 701)
        user = get_user_model().objects.create_user("player")
        entry = LibraryEntry.objects.create(user=user, game=direct, status="completed")
        review = Review.objects.create(user=user, game=direct, rating=9, comment="Published review")
        account = SteamAccount.objects.create(user=user, steam_id="123")
        owned = SteamOwnedGame.objects.create(steam_account=account, steam_app_id=801, game=direct,
                                             name=direct.title, playtime_minutes=70)
        self.assertEqual(import_game_from_steam(801), (direct, False))
        with self.assertRaises(CatalogConflict):
            import_game_from_steam(802)
        self.assertEqual(list(Game.objects.values_list("igdb_id", "steam_id")), [(701, 801)])
        for row in (entry, review, owned):
            row.refresh_from_db()
            self.assertEqual(row.game_id, direct.pk)
        self.assertEqual((entry.status, review.rating, owned.playtime_minutes), ("completed", 9, 70))
        fetch.assert_not_called()

    @patch("games.services.game_import.get_steam_game_by_id")
    @patch("games.services.game_import.get_game_by_id")
    def test_public_imports_and_steam_library_return_controlled_conflict(self, igdb, steam):
        user = get_user_model().objects.create_user("conflict-player")
        self.client.force_login(user)
        account = SteamAccount.objects.create(user=user, steam_id="123")
        owned = SteamOwnedGame.objects.create(steam_account=account, steam_app_id=802, name="Second edition")
        alias = Game.objects.create(title="First edition", steam_id=801, release_year=2020)
        confirmed(801, 701)
        confirmed(802, 701)
        for route, pk in (("import_igdb_game", 701), ("import_steam_game", 802), ("add_steam_game_to_library", 802)):
            with self.subTest(route=route):
                response = self.client.post(reverse(route, args=[pk]))
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["error"], "The catalog identity needs review.")
        alias.refresh_from_db()
        owned.refresh_from_db()
        self.assertIsNone(alias.igdb_id)
        self.assertIsNone(owned.game_id)
        self.assertFalse(LibraryEntry.objects.exists())
        igdb.assert_not_called()
        steam.assert_not_called()

    @patch("games.services.game_import.get_steam_game_by_id")
    def test_fresh_demo_is_excluded_but_client_game_proof_can_attach(self, fetch):
        direct = Game.objects.create(title="IGDB record", igdb_id=701, release_year=2020)
        confirmed(801, 701, full_game=False)
        confirmed(802, 701, full_game=False)
        now = timezone.now()
        save_steam_product(801, "GAME", SteamProduct.Source.CLIENT, now)
        save_steam_product(802, "demo", SteamProduct.Source.STORE, now)
        self.assertEqual(import_game_from_steam(801), (direct, False))
        direct.refresh_from_db()
        self.assertEqual(direct.steam_id, 801)
        fetch.assert_not_called()

    @patch("games.services.game_import.get_game_by_id", side_effect=igdb_payload)
    @patch("games.services.game_import.get_steam_game_by_id")
    def test_same_title_confirmed_non_games_do_not_block_single_or_batch_import(self, steam, fetch):
        for index, kind in enumerate(("demo", "dlc", "software", "tool"), 1):
            for app_id, igdb_id, batch in ((800 + index, 700 + index, False), (900 + index, 1000 + index, True)):
                with self.subTest(kind=kind, batch=batch):
                    name = igdb_payload(igdb_id)["name"]
                    steam.return_value = dict(steam_payload(app_id), name=name, type=kind)
                    confirmed(app_id, igdb_id, full_game=False)
                    demo, _ = import_game_from_steam(app_id)
                    if batch:
                        self.assertEqual(
                            import_igdb_batch({igdb_id: igdb_game_defaults(igdb_payload(igdb_id))}),
                            (1, 0, {igdb_id}, {}),
                        )
                    else:
                        self.assertTrue(import_game_from_igdb(igdb_id)[1])
                    self.assertNotEqual(Game.objects.get(igdb_id=igdb_id).pk, demo.pk)
                    demo.refresh_from_db()
                    self.assertIsNone(demo.igdb_id)
        self.assertEqual((steam.call_count, fetch.call_count), (8, 4))

    @patch("games.services.game_import.get_game_by_id")
    def test_unidentified_title_protection_handles_unicode_in_both_imports(self, fetch):
        Game.objects.create(title="Édition spéciale", release_year=2020)
        row = dict(igdb_payload(701), name="ÉDITION SPÉCIALE")
        fetch.return_value = row
        with self.assertRaisesMessage(CatalogConflict, "An unidentified record has this title"):
            import_game_from_igdb(701)
        self.assertEqual(import_igdb_batch({701: igdb_game_defaults(row)})[:3], (0, 0, set()))
        self.assertEqual(Game.objects.count(), 1)

    @patch("games.services.game_import.get_steam_game_by_id", side_effect=lambda app_id: dict(steam_payload(app_id), name="Edition"))
    @patch("games.services.game_import.get_game_by_id", side_effect=lambda igdb_id: dict(igdb_payload(igdb_id), name="Edition"))
    def test_same_title_editions_keep_separate_exact_identities(self, igdb, steam):
        for app_id, igdb_id in ((801, 701), (802, 702)):
            confirmed(app_id, igdb_id)
            direct, _ = import_game_from_igdb(igdb_id)
            self.assertEqual(import_game_from_steam(app_id), (direct, False))
        self.assertCountEqual(Game.objects.values_list("igdb_id", "steam_id"), [(701, 801), (702, 802)])
        self.assertEqual(igdb.call_count, 2)
        steam.assert_not_called()

    @patch("games.services.game_import.get_game_by_id", side_effect=igdb_payload)
    def test_confirmed_steam_alias_of_another_edition_does_not_block_same_title(self, fetch):
        for app_id, mapped, imported_id, batch in ((801, 701, 702, False), (803, 703, 704, True)):
            with self.subTest(batch=batch):
                row = igdb_payload(imported_id)
                alias = Game.objects.create(steam_id=app_id, title=row["name"], release_year=2020)
                confirmed(app_id, mapped)
                if batch:
                    self.assertEqual(import_igdb_batch({imported_id: igdb_game_defaults(row)}),
                                     (1, 0, {imported_id}, {}))
                else:
                    self.assertTrue(import_game_from_igdb(imported_id)[1])
                self.assertNotEqual(Game.objects.get(igdb_id=imported_id).pk, alias.pk)
                alias.refresh_from_db()
                self.assertIsNone(alias.igdb_id)
        fetch.assert_called_once_with(702)

    @patch("games.services.game_import.get_steam_game_by_id")
    def test_store_evidence_cannot_cross_link_a_different_app_or_contradictory_demo(self, fetch):
        confirmed(801, 701)
        fetch.return_value = dict(steam_payload(802), type="demo")
        with self.assertRaisesMessage(ValueError, "unexpected AppID"):
            import_game_from_steam(801)
        fetch.return_value = dict(steam_payload(801), type="demo")
        with self.assertRaisesMessage(CatalogConflict, "Steam Store reports a separate product"):
            import_game_from_steam(801)
        self.assertFalse(Game.objects.exists())
        self.assertEqual(SteamProduct.objects.get(pk=801).product_type, SteamProduct.Type.GAME)

    @patch("games.services.game_import.get_steam_game_by_id")
    def test_incomplete_steam_response_preserves_exact_product_without_inventing_metadata(self, fetch):
        fetch.return_value = dict(steam_payload(801), genres=None, developers=[None], release_date={"date": 2020},
                                  short_description={"text": "invalid"}, header_image=123)
        game, created = import_game_from_steam(801)
        self.assertTrue(created)
        self.assertEqual((game.steam_id, game.igdb_id, game.release_year), (801, None, 0))
        self.assertEqual((game.developer, game.genre, game.background_image), ("Unknown", "Unknown", ""))
        self.assertEqual(game.description, "No description available.")

    @patch("games.services.game_import.get_steam_game_by_id")
    def test_steam_library_add_reuses_confirmed_catalog_game_without_api(self, fetch):
        user = get_user_model().objects.create_user("steam-library-player")
        account = SteamAccount.objects.create(user=user, steam_id="234")
        game = Game.objects.create(title="IGDB catalog game", igdb_id=701, release_year=2020)
        confirmed(801, 701)
        owned = SteamOwnedGame.objects.create(steam_account=account, steam_app_id=801, name="Steam fixture")
        self.client.force_login(user)
        location = reverse("add_steam_game_to_library", args=[801])
        self.assertEqual(self.client.post(location).json()["game_id"], game.pk)
        self.assertFalse(self.client.post(location).json()["created"])
        self.assertEqual(LibraryEntry.objects.filter(user=user, game=game).count(), 1)
        owned.refresh_from_db()
        self.assertEqual(owned.game_id, game.pk)
        fetch.assert_not_called()

    @patch("games.management.commands.import_igdb_games.get_games")
    def test_batch_is_bounded_and_reuses_confirmed_aliases_on_repeat(self, fetch):
        counts = []
        for start, size in ((701, 2), (900, 20), (1000, 50)):
            alias = Game.objects.create(title="Steam alias", steam_id=start + 1000, release_year=2020)
            confirmed(alias.steam_id, start)
            fetch.return_value = [igdb_payload(pk) for pk in range(start, start + size)]
            with CaptureQueriesContext(connection) as query_count:
                call_command("import_igdb_games", "--limit", str(size), stdout=StringIO())
            counts.append(len(query_count))
            before = list(Game.objects.order_by("pk").values())
            call_command("import_igdb_games", "--limit", str(size), stdout=StringIO())
            self.assertEqual(list(Game.objects.order_by("pk").values()), before)
            self.assertEqual(Game.objects.get(igdb_id=start).pk, alias.pk)
        self.assertEqual(counts, [counts[0]] * 3)
        self.assertEqual(Game.objects.count(), 72)
        self.assertEqual(fetch.call_count, 6)

    def test_mapping_refresh_batches_writes_and_leaves_newer_evidence_intact(self):
        counts = []
        for start, size in ((701, 2), (900, 20)):
            started_at = timezone.now()
            newer = confirmed(start + 1000, start, checked_at=started_at + timedelta(seconds=1))
            confirmed(start + 1001, start + 1, checked_at=started_at - timedelta(seconds=1))
            new_apps = range(start + 1002, start + 1002 + size)
            matches = {
                app_id: SteamIgdbMatch("matched", (app_id,))
                for app_id in (start + 1000, start + 1001, *new_apps)
            }
            with CaptureQueriesContext(connection) as queries:
                saved = _save_identities(matches, started_at)
            counts.append(len(queries))
            self.assertEqual(set(saved), {start + 1001, *new_apps})
            newer.refresh_from_db()
            self.assertEqual(newer.metadata_id, start)
            self.assertFalse(IgdbGameMetadata.objects.filter(pk=start + 1000).exists())
            self.assertEqual(SteamIgdbIdentity.objects.get(pk=start + 1001).metadata_id, start + 1001)
        self.assertEqual(counts[0], counts[1])


class ConcurrentCatalogImportTests(TransactionTestCase):
    def test_steam_and_igdb_import_recheck_on_separate_sqlite_connections(self):
        confirmed(801, 701)
        barrier = Barrier(2, timeout=5)
        lock = Lock()
        database_connections = []

        def wait_for_other_request(payload):
            sqlite_connection = connections["default"]
            self.assertFalse(sqlite_connection.in_atomic_block)
            with lock:
                database_connections.append(sqlite_connection.connection)
            barrier.wait()
            return payload

        def worker(importer, pk):
            try:
                return importer(pk)
            finally:
                connections["default"].close()

        with patch("games.services.game_import.get_game_by_id", side_effect=lambda pk: wait_for_other_request(igdb_payload(pk))), \
                patch("games.services.game_import.get_steam_game_by_id", side_effect=lambda pk: wait_for_other_request(steam_payload(pk))), \
                ThreadPoolExecutor(max_workers=2) as pool:
            igdb = pool.submit(worker, import_game_from_igdb, 701)
            steam = pool.submit(worker, import_game_from_steam, 801)
            first, second = igdb.result(timeout=10), steam.result(timeout=10)
        self.assertEqual(len({id(db) for db in database_connections}), 2)
        self.assertEqual(first[0].pk, second[0].pk)
        self.assertEqual(sum(created for _, created in (first, second)), 1)
        self.assertEqual(list(Game.objects.values_list("igdb_id", "steam_id")), [(701, 801)])


class CatalogMergeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("merge-player")
        cls.account = SteamAccount.objects.create(user=cls.user, steam_id="345")

    def pair(self, igdb_id, app_id):
        source = Game.objects.create(title="Steam catalog title", steam_id=app_id, release_year=2020)
        target = Game.objects.create(title="Canonical catalog title", igdb_id=igdb_id, release_year=2021,
                                     description="Canonical metadata")
        confirmed(app_id, igdb_id)
        return CatalogMerge(source.pk, target.pk, igdb_id, app_id)

    def related_records(self, pair):
        entry = LibraryEntry.objects.create(user=self.user, game_id=pair.source_id, status="completed")
        LibraryEntry.objects.filter(pk=entry.pk).update(added_at=None)
        Review.objects.create(user=self.user, game_id=pair.source_id, rating=9, comment="Saved review")
        SteamOwnedGame.objects.create(steam_account=self.account, steam_app_id=pair.app_id, name="Saved Steam name",
                                      playtime_minutes=135, game_id=pair.source_id)

    def snapshot(self):
        return {model: list(model.objects.order_by("pk").values())
                for model in (Game, LibraryEntry, Review, SteamOwnedGame, IgdbGameMetadata, SteamIgdbIdentity, SteamProduct)}

    def test_command_dry_run_apply_and_rerun_preserve_fields(self):
        pair = self.pair(701, 801)
        self.related_records(pair)
        args = ["--pair", *map(str, (pair.source_id, pair.target_id, pair.igdb_id, pair.app_id))]
        baseline = self.snapshot()
        output = StringIO()
        with CaptureQueriesContext(connection) as queries:
            call_command("merge_catalog_games", *args, stdout=output)
        self.assertIn("Ready:", output.getvalue())
        self.assertTrue(all(not query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for query in queries))
        self.assertEqual(self.snapshot(), baseline)
        call_command("merge_catalog_games", *args, "--apply", stdout=StringIO())
        after = self.snapshot()
        self.assertEqual(after[Game], [
            dict(row, steam_id=pair.app_id) for row in baseline[Game] if row["id"] == pair.target_id
        ])
        for model in (LibraryEntry, Review, SteamOwnedGame):
            self.assertEqual(after[model], [dict(row, game_id=pair.target_id) for row in baseline[model]])
        for model in (IgdbGameMetadata, SteamIgdbIdentity, SteamProduct):
            self.assertEqual(after[model], baseline[model])
        output = StringIO()
        call_command("merge_catalog_games", *args, "--apply", stdout=output)
        self.assertIn("Already merged", output.getvalue())
        self.assertEqual(self.snapshot(), after)

    def test_conflicting_library_and_review_records_stop_before_any_merge(self):
        earlier, conflicting = self.pair(701, 801), self.pair(702, 802)
        self.related_records(earlier)
        with self.subTest(dependency="LibraryEntry"):
            for game_id in (conflicting.source_id, conflicting.target_id):
                LibraryEntry.objects.create(user=self.user, game_id=game_id, status="playing")
            before = self.snapshot()
            with self.assertRaisesMessage(CatalogConflict, "overlapping LibraryEntry"):
                merge_catalog_games([earlier, conflicting], apply=True)
            self.assertEqual(self.snapshot(), before)
        LibraryEntry.objects.filter(game_id__in=(conflicting.source_id, conflicting.target_id)).delete()
        with self.subTest(dependency="Review"):
            for game_id in (conflicting.source_id, conflicting.target_id):
                Review.objects.create(user=self.user, game_id=game_id, rating=5, comment="Existing review")
            before = self.snapshot()
            with self.assertRaisesMessage(CatalogConflict, "overlapping Review"):
                merge_catalog_games([earlier, conflicting], apply=True)
            self.assertEqual(self.snapshot(), before)

    def test_rollback_restores_both_pairs_after_failure_in_second_delete(self):
        first, second = self.pair(701, 801), self.pair(702, 802)
        self.related_records(first)
        self.related_records(second)
        before = self.snapshot()
        delete = Game.delete

        def fail_on_second(game, *args, **kwargs):
            game_id = game.pk
            result = delete(game, *args, **kwargs)
            if game_id == second.source_id:
                raise RuntimeError("Simulated failure")
            return result

        with patch.object(Game, "delete", fail_on_second), self.assertRaisesMessage(RuntimeError, "Simulated failure"):
            merge_catalog_games([first, second], apply=True)
        self.assertEqual(self.snapshot(), before)

    def test_merge_requires_exact_match_and_rejects_demo(self):
        pair = self.pair(701, 801)
        with self.assertRaises(CatalogConflict):
            merge_catalog_games([CatalogMerge(pair.source_id, pair.target_id, 702, 801)], apply=True)
        save_steam_product(801, "demo", SteamProduct.Source.CLIENT, timezone.now())
        before = self.snapshot()
        with self.assertRaises(CatalogConflict):
            merge_catalog_games([pair], apply=True)
        self.assertEqual(self.snapshot(), before)

    def test_merge_leaves_both_records_and_dependencies_when_reverse_mapping_conflicts(self):
        pair = self.pair(701, 801)
        self.related_records(pair)
        confirmed(802, 701)
        before = self.snapshot()
        with self.assertRaisesMessage(CatalogConflict, "Multiple possible Steam AppIDs"):
            merge_catalog_games([pair], apply=True)
        self.assertEqual(self.snapshot(), before)

    def test_merge_rejects_expired_evidence_but_recognizes_an_applied_pair(self):
        pair = self.pair(701, 801)
        self.related_records(pair)
        old = timezone.now() - timedelta(days=61)
        SteamIgdbIdentity.objects.filter(pk=801).update(last_checked=old)
        before = self.snapshot()
        for apply in (False, True):
            with self.subTest(apply=apply), self.assertRaisesMessage(CatalogConflict, "no current confirmed mapping"):
                merge_catalog_games([pair], apply=apply)
        self.assertEqual(self.snapshot(), before)
        SteamIgdbIdentity.objects.filter(pk=801).update(last_checked=timezone.now())
        SteamProduct.objects.filter(pk=801).update(type_checked_at=old)
        with self.assertRaisesMessage(CatalogConflict, "no current confirmation"):
            merge_catalog_games([pair], apply=True)
        SteamProduct.objects.filter(pk=801).update(type_checked_at=timezone.now())
        merge_catalog_games([pair], apply=True)
        SteamIgdbIdentity.objects.filter(pk=801).update(last_checked=old)
        SteamProduct.objects.filter(pk=801).update(type_checked_at=old)
        after = self.snapshot()
        output = StringIO()
        call_command("merge_catalog_games", "--pair", *map(str, (pair.source_id, pair.target_id, 701, 801)),
                     "--apply", stdout=output)
        self.assertIn("Already merged", output.getvalue())
        self.assertEqual(self.snapshot(), after)
