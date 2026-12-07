import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from requests import HTTPError, Response

from games.models import Game, IgdbGameMetadata, LibraryEntry, SteamAccount, SteamIgdbIdentity, SteamIntegrationGate, SteamProduct
from games.services.igdb_recommendation_candidates import ExternalIgdbGame
from games.services.preference_profile import build_user_preference_profile
from games.services.recommendation_ranking import rank_local_recommendations, rank_recommendations
from games.services.steam_library_enrichment import enrich_synced_library
from games.services.steam_sync import sync_steam_library


def igdb_answer(endpoint, statement):
    if endpoint == "external_game_sources":
        return [{"id": 10, "name": "Steam"}]
    if endpoint == "external_games":
        return [
            {"id": int(app), "uid": app, "game": int(app) + 1000, "external_game_source": 10}
            for app in re.findall(r'"(\d+)"', statement) if app != "98"
        ]
    app_ids = re.search(r"where id = \(([^)]+)\)", statement)[1]
    return [{"id": int(igdb_id), "genres": [7], "themes": [8], "game_modes": [9]} for igdb_id in app_ids.split(",")]


@override_settings(STEAM_API_KEY="fixture-steam-key")
class SteamLibraryEnrichmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="metadata-enrichment")
        cls.account = SteamAccount.objects.create(user=cls.user, steam_id="76561198000001004")

    def setUp(self):
        self.client.force_login(self.user)
        patcher = patch("games.services.steam_library_enrichment.query_igdb", side_effect=igdb_answer)
        self.igdb = patcher.start()
        self.addCleanup(patcher.stop)

    def product(self, app_id, *, product_type=SteamProduct.Type.GAME):
        return SteamProduct.objects.create(steam_app_id=app_id, product_type=product_type,
                                           source=SteamProduct.Source.CATALOG, source_type=product_type,
                                           type_checked_at=timezone.now())

    def successful_sync(self, *app_ids):
        SteamAccount.objects.filter(pk=self.account.pk).update(next_sync_allowed_at=None)
        with patch("games.services.steam_sync.get_owned_games", return_value=[
            {"appid": app, "playtime_forever": 180} for app in app_ids
        ]):
            payload = self.client.post(reverse("steam_sync_library"), HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        self.assertEqual(payload["outcome"], "success")
        return payload

    def enrich(self):
        return self.client.post(reverse("steam_enrich_library")).json()

    @patch("games.services.steam_products._catalog_page")
    def test_new_app_is_classified_then_mapped_after_the_sync_response(self, catalog):
        catalog.side_effect = [((), None), ((70,), None)]
        sync = self.successful_sync(70)
        self.assertEqual(sync["steam"]["games_count"], 1)
        catalog.assert_not_called()
        self.igdb.assert_not_called()
        self.assertEqual(self.enrich(), {"outcome": "complete", "changed": True})
        self.assertEqual(SteamProduct.objects.get(pk=70).product_type, "game")
        self.assertEqual(SteamIgdbIdentity.objects.get(pk=70).metadata_id, 1070)
        self.assertTrue(IgdbGameMetadata.objects.filter(pk=1070, genres=[7]).exists())
        self.assertEqual(self.igdb.call_count, 3)
        self.assertEqual(self.enrich(), {"outcome": "skipped", "changed": False})

    @patch("games.services.steam_products._catalog_page")
    def test_fresh_data_skips_api_and_stale_metadata_refreshes_only_the_metadata(self, catalog):
        self.product(70)
        metadata = IgdbGameMetadata.objects.create(pk=1070, genres=[7], keywords=[12], fetched_at=timezone.now())
        SteamIgdbIdentity.objects.create(pk=70, status="matched", metadata=metadata, last_checked=timezone.now())
        self.successful_sync(70)
        self.assertEqual(self.enrich()["outcome"], "complete")
        self.igdb.assert_not_called()
        catalog.assert_not_called()
        IgdbGameMetadata.objects.filter(pk=1070).update(fetched_at=timezone.now() - timedelta(days=8))
        self.successful_sync(70)
        self.assertTrue(self.enrich()["changed"])
        self.assertEqual([call.args[0] for call in self.igdb.call_args_list], ["games"])
        metadata.refresh_from_db()
        self.assertEqual(metadata.keywords, [12])
        catalog.assert_not_called()

    @patch("games.services.steam_products._catalog_page")
    def test_missing_mapping_respects_ttl_and_confirmed_demo_is_excluded(self, catalog):
        self.product(98)
        self.product(99, product_type=SteamProduct.Type.DEMO)
        self.successful_sync(98, 99)
        self.assertEqual(self.enrich()["outcome"], "complete")
        self.assertEqual(self.igdb.call_count, 2)
        self.assertEqual(SteamIgdbIdentity.objects.get(pk=98).status, "missing")
        self.assertFalse(SteamIgdbIdentity.objects.filter(pk=99).exists())
        self.igdb.reset_mock()
        self.successful_sync(98, 99)
        self.enrich()
        self.igdb.assert_not_called()
        catalog.assert_not_called()

    def test_request_budget_defers_metadata_until_next_successful_sync(self):
        self.product(70)
        with override_settings(STEAM_ENRICHMENT_IGDB_REQUEST_LIMIT=2):
            self.successful_sync(70)
            self.assertEqual(self.enrich()["outcome"], "partial")
        self.assertEqual(self.igdb.call_count, 2)
        self.assertIsNone(IgdbGameMetadata.objects.get(pk=1070).fetched_at)
        self.igdb.reset_mock()
        self.successful_sync(70)
        self.assertEqual(self.enrich()["outcome"], "complete")
        self.assertEqual([call.args[0] for call in self.igdb.call_args_list], ["games"])

    @patch("games.services.steam_products._catalog_page")
    @override_settings(STEAM_ENRICHMENT_PRODUCT_REQUEST_LIMIT=1, STEAM_ENRICHMENT_APP_LIMIT=2)
    def test_product_budget_can_process_more_apps_after_the_next_sync(self, catalog):
        catalog.side_effect = [((), None), ((70, 71), None)]
        self.successful_sync(70, 71, 72)
        self.assertEqual(self.enrich()["outcome"], "partial")
        self.assertEqual(catalog.call_count, 1)
        self.successful_sync(70, 71, 72)
        self.assertEqual(self.enrich()["outcome"], "partial")
        self.assertEqual(catalog.call_count, 2)
        self.assertEqual(SteamProduct.objects.filter(product_type="game").count(), 2)

    def test_partial_igdb_reply_keeps_other_metadata_and_confirmed_ownership(self):
        for app_id in (70, 71):
            self.product(app_id)
        self.successful_sync(70, 71)
        self.igdb.side_effect = lambda endpoint, statement: (
            [{"id": 1070, "genres": [7]}, {"id": 1071, "rating": -100}] if endpoint == "games"
            else igdb_answer(endpoint, statement)
        )
        self.assertEqual(self.enrich()["outcome"], "partial")
        self.assertTrue(IgdbGameMetadata.objects.filter(pk=1070, genres=[7]).exists())
        self.assertIsNone(IgdbGameMetadata.objects.get(pk=1071).fetched_at)
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_sync_result, "success")
        self.assertEqual(self.account.owned_games.count(), 2)

    def test_igdb_retry_after_is_shared_without_blocking_ownership_sync(self):
        self.product(70)
        self.successful_sync(70)
        response = Response()
        response.status_code = 429
        response.headers["Retry-After"] = "240"
        self.igdb.side_effect = HTTPError(response=response)
        self.assertEqual(self.enrich()["outcome"], "partial")
        gate = SteamIntegrationGate.objects.get(pk=SteamIntegrationGate.Key.ENRICHMENT)
        self.assertGreater(gate.retry_after, timezone.now() + timedelta(seconds=230))

        other = User.objects.create_user(username="second-account")
        other_account = SteamAccount.objects.create(user=other, steam_id="76561198000001005")
        self.client.force_login(other)
        with patch("games.services.steam_sync.get_owned_games", return_value=[{"appid": 71}]):
            self.assertEqual(self.client.post(reverse("steam_sync_library"),
                                              HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()["outcome"], "success")
        self.assertEqual(self.enrich()["outcome"], "cooldown")
        self.assertTrue(other_account.owned_games.filter(steam_app_id=71).exists())
        self.igdb.assert_called_once()

    def test_enrichment_route_requires_auth_post_csrf_and_a_successful_sync(self):
        url = reverse("steam_enrich_library")
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.enrich()["outcome"], "skipped")
        self.client.logout()
        self.assertEqual(self.client.post(url).status_code, 302)
        self.client.force_login(self.user)
        self.client.handler.enforce_csrf_checks = True
        self.assertEqual(self.client.post(url).status_code, 403)
        self.igdb.assert_not_called()

    def test_updated_playtime_and_owned_exclusions_reach_recommendations(self):
        for app_id in (70, 71, 72):
            self.product(app_id)
            metadata = IgdbGameMetadata.objects.create(pk=app_id + 1000, genres=[7], themes=[8])
            SteamIgdbIdentity.objects.create(pk=app_id, status="matched", metadata=metadata, last_checked=timezone.now())
        candidate = Game.objects.create(title="Newly acquired", steam_id=70, igdb_id=1070,
                                        genre="Action", release_year=2020)
        external = []
        for app in (70, 80):
            metadata = IgdbGameMetadata(igdb_id=app + 2000, genres=[7], themes=[8])
            external.append((ExternalIgdbGame(app + 2000, f"External {app}", 2020, None,
                                               ("Action",), (app,), metadata), metadata))
        self.assertIn(candidate.pk, {game.game_id for game in rank_local_recommendations(self.user).items})
        self.successful_sync(70, 71, 72)
        self.assertEqual(self.enrich()["outcome"], "complete")
        first = build_user_preference_profile(self.user)
        self.assertTrue(all(preference.playtime_minutes == 180 for preference in first.games))
        with patch("games.services.steam_sync.get_owned_games", return_value=[{"appid": 70, "playtime_forever": 340}]):
            SteamAccount.objects.filter(pk=self.account.pk).update(next_sync_allowed_at=None)
            self.assertEqual(sync_steam_library(self.user.pk), "success")
        next_profile = build_user_preference_profile(self.user)
        self.assertEqual(next(game.playtime_minutes for game in next_profile.games if 70 in game.steam_app_ids), 340)
        self.assertNotIn(candidate.pk, {game.game_id for game in rank_local_recommendations(self.user).items})
        with patch("games.services.recommendation_ranking.discover_external_candidates", return_value=external):
            items = rank_recommendations(self.user).items
        self.assertIn("External 80", {game.title for game in items})
        self.assertNotIn("External 70", {game.title for game in items})


class ConcurrentSteamEnrichmentTests(TransactionTestCase):
    def test_concurrent_enrichment_and_delayed_disconnected_reply(self):
        user = User.objects.create_user(username="concurrent-steam-enrichment")
        account = SteamAccount.objects.create(user=user, steam_id="76561198000001006", last_synced_at=timezone.now())
        account.owned_games.create(steam_app_id=70, name="Fixture")
        SteamProduct.objects.create(pk=70, product_type="game", source="steam_catalog",
                                    source_type="game", type_checked_at=timezone.now())
        entered, release = Event(), Event()

        def delayed(endpoint, query):
            self.assertFalse(connection.in_atomic_block)
            if endpoint == "external_games":
                entered.set()
                self.assertTrue(release.wait(10))
            return igdb_answer(endpoint, query)

        def enrich():
            close_old_connections()
            try:
                return enrich_synced_library(user.pk, account.pk)
            finally:
                connection.close()

        with patch("games.services.steam_library_enrichment.query_igdb", side_effect=delayed), ThreadPoolExecutor() as pool:
            worker = pool.submit(enrich)
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(enrich_synced_library(user.pk, account.pk), ("enriching", False))
                self.client.force_login(user)
                self.client.post(reverse("steam_disconnect"), {"connection_id": account.pk})
                SteamAccount.objects.create(user=user, steam_id=account.steam_id)
            finally:
                release.set()
            self.assertEqual(worker.result(timeout=10), ("superseded", False))
        self.assertFalse(SteamIgdbIdentity.objects.exists())
        self.assertFalse(IgdbGameMetadata.objects.exists())
        self.assertFalse(LibraryEntry.objects.exists())
