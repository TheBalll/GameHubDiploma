from datetime import timedelta
from email.utils import format_datetime
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import caches
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from games.models import Game, IgdbGameMetadata, LibraryEntry, Review, SteamAccount, SteamIgdbIdentity
from games.models import SteamOwnedGame, SteamProduct
from games.services.game_import import import_game_from_steam
from games.services.igdb_recommendation_candidates import ExternalIgdbGame, _external_game
from games.services.library_entries import add_catalog_game, catalog_game_ids_for_igdb
from games.services.metadata_enrichment import enrich_igdb_metadata, enrich_steam_metadata
from games.services.preference_profile import build_user_preference_profile
from games.services.recommendation_ranking import _with_external_candidates, rank_local_recommendations, rank_recommendations
from games.services.steam_igdb_mapping import SteamIgdbMatch
from games.services.steam_products import enrich_steam_products, save_steam_product


Type = SteamProduct.Type
Source = SteamProduct.Source


def product(app_id, raw_type, *, source=Source.CLIENT, checked_at=None):
    return save_steam_product(app_id, raw_type, source, checked_at or timezone.now())


def new_game(title, **fields):
    return Game.objects.create(title=title, description="", genre="Action", release_year=2020, developer="Studio", **fields)


@override_settings(STEAM_API_KEY="", CACHES={
    **settings.CACHES,
    "steam_catalog_checks": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "steam-product-tests"},
})
class SteamProductServiceTests(TestCase):
    def setUp(self):
        caches["steam_catalog_checks"].clear()

    def test_conflicting_sources_and_successful_unknown_preserve_the_strongest_type(self):
        now = timezone.now()
        self.assertTrue(product(501, "game", source=Source.STORE, checked_at=now))
        self.assertEqual(SteamProduct.objects.get(pk=501).product_type, Type.UNKNOWN)
        self.assertTrue(product(501, "software", source=Source.CATALOG, checked_at=now))
        self.assertTrue(product(501, "Application", checked_at=now))
        newer = now + timedelta(hours=1)
        self.assertFalse(product(501, "game", source=Source.CATALOG, checked_at=newer))
        self.assertFalse(product(501, "demo", source=Source.STORE, checked_at=newer))
        self.assertFalse(product(501, "Application", checked_at=now))
        self.assertTrue(product(501, "software", source=Source.CATALOG, checked_at=newer))
        row = SteamProduct.objects.get(pk=501)
        self.assertEqual((row.product_type, row.source, row.source_type, row.type_checked_at),
                         (Type.SOFTWARE, Source.CLIENT, "Application", newer))

    def test_newer_evidence_from_the_same_authority_can_correct_a_known_type(self):
        now = timezone.now()
        product(501, "Application", checked_at=now)
        self.assertFalse(product(501, "Demo", checked_at=now))
        self.assertTrue(product(501, "Demo", checked_at=now + timedelta(seconds=1)))
        self.assertFalse(product(501, "Application", checked_at=now))
        self.assertEqual(SteamProduct.objects.get(pk=501).product_type, Type.DEMO)

    def test_database_enforces_one_positive_app_id_and_valid_type(self):
        product(501, "Tool")
        for fields in ({"steam_app_id": 501}, {"steam_app_id": 0}, {"steam_app_id": 502, "product_type": "bogus"}):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                SteamProduct.objects.create(**fields)
        self.assertEqual(SteamProduct.objects.get().product_type, Type.OTHER)

    @override_settings(STEAM_API_KEY="fixture-key")
    @patch("games.services.steam_products.requests.get")
    def test_one_filtered_catalog_page_classifies_multiple_exact_app_ids(self, get):
        get.return_value.json.return_value = {"response": {"apps": [{"appid": 501}, {"appid": 503}]}}
        result = enrich_steam_products([501, 503, 501], request_limit=1)
        self.assertEqual((result.requests, result.updated, result.deferred), (1, 2, 0))
        self.assertEqual(dict(SteamProduct.objects.values_list("pk", "product_type")), {501: Type.SOFTWARE, 503: Type.SOFTWARE})
        self.assertEqual(get.call_args.kwargs["params"]["last_appid"], 500)
        self.assertEqual(get.call_args.kwargs["params"]["include_games"], "false")
        self.assertEqual(get.call_args.kwargs["params"]["include_software"], "true")
        get.assert_called_once()

    @override_settings(STEAM_API_KEY="fixture-key")
    @patch("games.services.steam_products.get_steam_game_by_id")
    @patch("games.services.steam_products.requests.get")
    def test_game_category_requires_exact_membership_and_does_not_need_store_details(self, get, store):
        software, games = (requests.Response(), requests.Response())
        for response, body in ((software, b'{"response":{"apps":[]}}'), (games, b'{"response":{"apps":[{"appid":501}]}}')):
            response.status_code = 200
            response._content = body
        get.side_effect = [software, games]
        result = enrich_steam_products([501, 502], request_limit=2)
        self.assertEqual((result.requests, result.updated, result.deferred), (2, 1, 1))
        self.assertEqual(SteamProduct.objects.get(pk=501).product_type, Type.GAME)
        self.assertFalse(SteamProduct.objects.filter(pk=502).exists())
        store.assert_not_called()

    @patch("games.services.steam_products.get_steam_game_by_id")
    def test_fresh_known_and_unknown_types_use_their_own_ttl(self, get):
        now = timezone.now()
        product(501, "Demo", checked_at=now - timedelta(days=29))
        product(502, "game", source=Source.STORE, checked_at=now - timedelta(days=6))
        product(503, "Demo", checked_at=now - timedelta(days=30))
        product(504, "game", source=Source.STORE, checked_at=now - timedelta(days=7))
        get.side_effect = lambda app_id: {"steam_appid": app_id, "type": "demo"}
        result = enrich_steam_products([501, 502, 503, 504])
        self.assertEqual((result.requests, result.skipped), (2, 2))
        self.assertEqual([call.args for call in get.call_args_list], [(503,), (504,)])

    @patch("games.services.steam_products.get_steam_game_by_id")
    def test_transport_timeout_and_invalid_product_payload_preserve_known_evidence(self, get):
        when = timezone.now() - timedelta(days=40)
        for app_id in (501, 502, 503, 504):
            product(app_id, "Application", checked_at=when)
        get.side_effect = [
            requests.Timeout(), {"steam_appid": 999, "type": "demo"}, {"steam_appid": 503}, None,
        ]
        result = enrich_steam_products([501, 502, 503, 504])
        self.assertEqual((result.requests, result.failed, result.updated), (4, 4, 0))
        self.assertEqual(set(SteamProduct.objects.values_list("product_type", "type_checked_at")), {(Type.SOFTWARE, when)})

    @patch("games.services.steam.requests.get")
    def test_store_response_cannot_classify_a_different_app_id(self, get):
        get.return_value.json.return_value = {"501": {"success": True, "data": {"steam_appid": 502, "type": "demo"}}}
        result = enrich_steam_products([501])
        self.assertEqual((result.requests, result.failed), (1, 1))
        self.assertFalse(SteamProduct.objects.exists())
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    @patch("games.services.steam_products.get_steam_game_by_id")
    def test_rate_limit_defers_future_invocations_even_with_force(self, get):
        now = timezone.now().replace(microsecond=0)
        when = now - timedelta(days=40)
        product(501, "DLC", checked_at=when)
        response = requests.Response()
        response.status_code = 429
        response.headers["Retry-After"] = format_datetime(now + timedelta(minutes=5), usegmt=True)
        get.side_effect = requests.HTTPError(response=response)
        with patch("games.services.steam_products.timezone.now", return_value=now):
            first = enrich_steam_products([501, 502], request_limit=2)
            second = enrich_steam_products([502], force=True)
        self.assertEqual(first.retry_after, now + timedelta(minutes=5))
        self.assertEqual((first.requests, first.deferred, second.requests, second.deferred), (1, 2, 0, 1))
        row = SteamProduct.objects.get(pk=501)
        self.assertEqual((row.product_type, row.type_checked_at, row.retry_after), (Type.DLC, when, first.retry_after))
        get.assert_called_once_with(501)

    @patch("games.services.steam_products.get_steam_game_by_id")
    def test_command_caps_requests_and_reports_deferred_products(self, get):
        get.return_value = {"steam_appid": 501, "type": "demo"}
        output = StringIO()
        call_command("enrich_steam_products", "501", "502", "--limit", "1", stdout=output)
        self.assertIn("HTTP requests: 1.", output.getvalue())
        self.assertIn("Deferred: 1.", output.getvalue())
        get.assert_called_once_with(501)

    @override_settings(STEAM_API_KEY="fixture-key")
    @patch("games.services.steam_products.get_steam_game_by_id")
    @patch("games.services.steam_products._catalog_page", return_value=((), None))
    def test_request_budgets_make_progress_across_separate_cache_instances(self, catalog, store):
        for app_id, limit, expected in ((501, 1, [1, 1, 1, 0]), (502, 2, [2, 1, 0]), (503, None, [3, 0])):
            with self.subTest(limit=limit), TemporaryDirectory() as directory:
                options = [] if limit is None else ["--limit", str(limit)]
                store.return_value = {"steam_appid": app_id, "type": "demo"}
                catalog.reset_mock()
                store.reset_mock()
                config = {
                    **settings.CACHES,
                    "steam_catalog_checks": {
                        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache", "LOCATION": directory,
                    },
                }
                requests_by_run = []
                for _ in expected:
                    output = StringIO()
                    with override_settings(CACHES=config):
                        call_command("enrich_steam_products", str(app_id), *options, stdout=output)
                    count = output.getvalue().split(".", 1)[0].removeprefix("HTTP requests: ")
                    requests_by_run.append(int(count))
                self.assertEqual(requests_by_run, expected)
                self.assertEqual([call.args for call in catalog.call_args_list], [
                    (Type.SOFTWARE, app_id - 1), (Type.GAME, app_id - 1),
                ])
                store.assert_called_once_with(app_id)
                self.assertEqual(SteamProduct.objects.get(pk=app_id).product_type, Type.DEMO)

    @override_settings(STEAM_API_KEY="fixture-key")
    @patch("games.services.steam_products.get_steam_game_by_id")
    @patch("games.services.steam_products._catalog_page")
    def test_single_request_budget_can_confirm_a_game_and_force_a_new_check(self, catalog, store):
        catalog.side_effect = [((), None), ((501,), None), ((), None), ((501,), None)]
        for force in (False, True):
            first = enrich_steam_products([501], request_limit=1, force=force)
            second = enrich_steam_products([501], request_limit=1, force=force)
            self.assertEqual((first.requests, first.deferred), (1, 1))
            self.assertEqual((second.requests, second.updated), (1, 1))
            self.assertEqual(SteamProduct.objects.get(pk=501).product_type, Type.GAME)
        store.assert_not_called()

    @override_settings(STEAM_API_KEY="fixture-key")
    @patch("games.services.steam_products.get_steam_game_by_id", return_value={"steam_appid": 501, "type": "game"})
    @patch("games.services.steam_products._catalog_page", side_effect=requests.Timeout)
    def test_catalog_timeouts_do_not_starve_store_or_confirm_ambiguous_game(self, catalog, store):
        for _ in range(3):
            result = enrich_steam_products([501], request_limit=1)
            self.assertEqual(result.requests, 1)
        self.assertEqual(catalog.call_count, 2)
        store.assert_called_once_with(501)
        row = SteamProduct.objects.get(pk=501)
        self.assertEqual((row.product_type, row.source), (Type.UNKNOWN, Source.STORE))
        self.assertEqual(enrich_steam_products([501], request_limit=1).requests, 0)

    @patch("games.services.game_import.get_steam_game_by_id")
    def test_reuses_import_response_and_never_heuristically_links_demo_to_game(self, get):
        base = new_game("Shared Name")
        get.return_value = {
            "steam_appid": 501, "type": "demo", "name": base.title,
            "developers": [base.developer], "release_date": {"date": "January 1, 2020"},
        }
        demo, created = import_game_from_steam(501)
        self.assertTrue(created)
        self.assertNotEqual(base.pk, demo.pk)
        self.assertEqual(SteamProduct.objects.get(pk=501).product_type, Type.DEMO)
        self.assertEqual(import_game_from_steam(501), (demo, False))
        get.assert_called_once_with(501)


class SteamProductConsumerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="game-player")
        cls.account = SteamAccount.objects.create(user=cls.user, steam_id="1234")

    def own(self, app_id, *, game=None):
        return SteamOwnedGame.objects.create(
            steam_account=self.account, steam_app_id=app_id, name=f"Steam Product {app_id}", playtime_minutes=240, game=game,
        )

    @patch("games.services.metadata_enrichment.SteamIgdbMapper.resolve")
    def test_only_fresh_known_non_games_with_missing_identity_use_the_long_interval(self, resolve):
        now = timezone.now()
        for app_id in range(501, 508):
            self.own(app_id)
        for app_id, age in ((501, 2), (502, 30), (503, 2), (505, 2), (507, 2)):
            SteamIgdbIdentity.objects.create(steam_app_id=app_id, status="missing", last_checked=now-timedelta(days=age))
        product(501, "Demo")
        product(502, "Application")
        product(503, "game", source=Source.STORE)
        product(504, "Demo")
        product(505, "Demo", checked_at=now-timedelta(days=31))
        product(506, "DLC")
        SteamIgdbIdentity.objects.create(
            steam_app_id=506, status="ambiguous", last_checked=now-timedelta(days=8), candidate_igdb_ids=[801, 802],
        )
        resolve.side_effect = lambda apps, **kwargs: {app: SteamIgdbMatch("missing", ()) for app in apps}
        enrich_steam_metadata(dry_run=True)
        self.assertEqual(set(resolve.call_args.args[0]), {502, 503, 504, 505, 506, 507})
        enrich_steam_metadata(dry_run=True, force=True)
        self.assertEqual(set(resolve.call_args.args[0]), set(range(501, 508)))

    def test_non_game_products_have_no_preference_signals_and_keep_explicit_data(self):
        for app_id, raw in enumerate(("Demo", "Application", "DLC", "Tool"), 501):
            game = new_game(raw, steam_id=app_id, igdb_id=app_id)
            IgdbGameMetadata.objects.create(igdb_id=app_id, genres=[17], themes=[21])
            self.own(app_id, game=game)
            LibraryEntry.objects.create(user=self.user, game=game, status="completed")
            Review.objects.create(user=self.user, game=game, rating=10, comment="Saved review")
            product(app_id, raw)
        profile = build_user_preference_profile(self.user)
        self.assertFalse(profile.has_preferences)
        self.assertEqual(len(profile.games), 4)
        for game in profile.games:
            self.assertEqual((game.score, game.genres, game.catalog_genres), (0.0, (), ()))
            self.assertEqual((game.owned_on_steam, game.playtime_minutes, game.rating, game.library_status, game.has_review),
                             (True, 240, 10, "completed", True))
        self.assertEqual(LibraryEntry.objects.filter(user=self.user).count(), 4)
        self.assertEqual(Review.objects.filter(user=self.user, comment="Saved review").count(), 4)
        self.assertEqual(SteamOwnedGame.objects.filter(steam_account=self.account, playtime_minutes=240).count(), 4)

    def test_missing_and_unknown_product_types_have_the_same_preferences(self):
        game = new_game("Available game", steam_id=501, igdb_id=901)
        IgdbGameMetadata.objects.create(igdb_id=901, genres=[19])
        self.own(501, game=game)
        before = build_user_preference_profile(self.user)
        product(501, "game", source=Source.STORE)
        self.assertEqual(build_user_preference_profile(self.user), before)
        self.assertGreater(before.games[0].score, 0)

    def test_owned_demo_with_stale_base_game_link_does_not_exclude_base_game(self):
        base = new_game("Base Game", igdb_id=901)
        demo = new_game("Unowned Demo", steam_id=502, igdb_id=902)
        self.own(501, game=base)
        product(501, "Demo")
        product(502, "Demo")
        metadata = IgdbGameMetadata.objects.create(igdb_id=901, genres=[20])
        SteamIgdbIdentity.objects.create(steam_app_id=501, metadata=metadata, status="matched", last_checked=timezone.now())
        product(503, "Game")
        SteamIgdbIdentity.objects.create(steam_app_id=503, metadata=metadata, status="matched", last_checked=timezone.now())
        self.assertEqual([item.game_id for item in rank_local_recommendations(self.user).items], [base.pk])
        self.assertEqual(SteamOwnedGame.objects.get(steam_app_id=501).game_id, base.pk)
        self.assertNotEqual(demo.pk, base.pk)

    @patch("games.services.metadata_enrichment.query_igdb")
    @patch("games.services.metadata_enrichment.SteamIgdbMapper.resolve")
    def test_enrichment_rejects_demo_alias_and_keeps_base_game_eligible(self, resolve, query):
        base = new_game("Base game", igdb_id=901)
        demo = new_game("Separate demo", steam_id=501)
        self.own(501, game=demo)
        product(501, "Demo")
        metadata = IgdbGameMetadata.objects.create(igdb_id=901, genres=[20], fetched_at=timezone.now())
        self.assertIn(base.pk, {item.game_id for item in rank_local_recommendations(self.user).items})
        resolve.return_value = {501: SteamIgdbMatch("matched", (901,))}

        summary = enrich_steam_metadata()
        self.assertEqual(summary.conflict, 1)
        identity = SteamIgdbIdentity.objects.get(pk=501)
        self.assertEqual((identity.status, identity.metadata_id, identity.candidate_igdb_ids), ("conflict", None, [901]))
        query.assert_not_called()
        self.assertIn(base.pk, {item.game_id for item in rank_local_recommendations(self.user).items})
        self.assertEqual({game.identity for game in build_user_preference_profile(self.user).games}, {("steam", 501)})

        query.return_value = [{"id": 901, "keywords": [42]}]
        self.assertEqual(enrich_igdb_metadata([901], force=True).enriched, 1)
        metadata.refresh_from_db()
        self.assertEqual((metadata.genres, metadata.keywords), ([20], [42]))
        resolve.reset_mock()
        query.reset_mock()
        self.assertEqual(enrich_steam_metadata().skipped, 1)
        self.assertEqual(enrich_igdb_metadata([901]).skipped, 1)
        resolve.assert_not_called()
        query.assert_not_called()

    @patch("games.services.metadata_enrichment.query_igdb")
    @patch("games.services.metadata_enrichment.SteamIgdbMapper.resolve")
    def test_exact_product_and_full_game_confirmed_mappings_are_preserved(self, resolve, query):
        separate = new_game("Separate product", steam_id=501, igdb_id=901)
        full = new_game("Full game", steam_id=502, igdb_id=902)
        new_game("Another base game", igdb_id=903)
        self.own(501, game=separate)
        self.own(502, game=full)
        self.own(503)
        product(501, "DLC")
        product(502, "Game")
        product(503, "game", source=Source.STORE)
        self.assertEqual(SteamProduct.objects.get(pk=503).product_type, Type.UNKNOWN)
        query.return_value = [{"id": 901, "genres": [31]}, {"id": 902, "genres": [32]}, {"id": 904, "genres": [33]}]
        resolve.return_value = {
            app_id: SteamIgdbMatch("matched", (igdb_id,)) for app_id, igdb_id in ((501, 901), (502, 902), (503, 904))
        }
        self.assertEqual(enrich_steam_metadata().enriched, 3)

        original = SteamIgdbIdentity.objects.get(pk=501)
        resolve.return_value[501] = SteamIgdbMatch("matched", (903,))
        query.return_value = [{"id": 902, "genres": [32]}, {"id": 904, "genres": [33]}]
        summary = enrich_steam_metadata(force=True)
        self.assertEqual((summary.skipped, summary.checked), (1, 2))
        self.assertEqual(SteamIgdbIdentity.objects.get(pk=501).last_checked, original.last_checked)
        self.assertEqual(dict(SteamIgdbIdentity.objects.values_list("steam_app_id", "metadata_id")),
                         {501: 901, 502: 902, 503: 904})
        self.assertFalse(IgdbGameMetadata.objects.filter(pk=903).exists())

    @patch("games.services.metadata_enrichment.SteamIgdbMapper.resolve")
    def test_mapping_write_rechecks_product_evidence_observed_during_request(self, resolve):
        self.own(501)

        def find_match(*args, **kwargs):
            product(501, "Demo")
            return {501: SteamIgdbMatch("matched", (901,))}

        resolve.side_effect = find_match
        summary = enrich_steam_metadata()
        self.assertEqual(summary.conflict, 1)
        self.assertEqual(SteamIgdbIdentity.objects.get(pk=501).status, "conflict")
        self.assertFalse(IgdbGameMetadata.objects.filter(pk=901).exists())

    @patch("games.services.metadata_enrichment.query_igdb")
    @patch("games.services.recommendation_ranking.discover_external_candidates")
    def test_bad_reverse_links_do_not_hide_local_or_external_base_games(self, discover, query):
        now = timezone.now()
        expired = now - timedelta(days=61)
        cards, base_ids, expected_steam_keys = [], set(), set()
        for index, (raw, product_at, mapped_at) in enumerate((
            ("Demo", now, now), ("Application", now, expired),
            ("DLC", expired, now), ("Tool", expired, expired),
        )):
            for scope in ("local", "external"):
                app_id = 501 + index * 2 + (scope == "external")
                igdb_id = app_id + 400
                metadata = IgdbGameMetadata.objects.create(pk=igdb_id, genres=[17])
                SteamIgdbIdentity.objects.create(steam_app_id=app_id, metadata=metadata, status="matched",
                                                 last_checked=mapped_at)
                product(app_id, raw, checked_at=product_at)
                if scope == "local":
                    base = new_game(f"Base game {app_id}", igdb_id=igdb_id)
                    self.own(app_id, game=base)
                    base_ids.add(igdb_id)
                else:
                    self.own(app_id)
                    card = ExternalIgdbGame(igdb_id, f"External base game {app_id}", None, None, (),
                                            (app_id,) if index % 2 == 0 else (), None)
                    cards.append((card, metadata))
                expected_steam_keys.add(("steam", app_id))
        discover.return_value = cards
        for igdb_id in (1001, 1002):
            seed = new_game(f"Rated full game {igdb_id}", igdb_id=igdb_id)
            IgdbGameMetadata.objects.create(pk=igdb_id, genres=[17])
            Review.objects.create(user=self.user, game=seed, rating=9, comment="Fixture")

        self.assertEqual({game.identity for game in build_user_preference_profile(self.user).games if game.owned_on_steam},
                         expected_steam_keys)
        self.assertEqual({item.igdb_id for item in rank_local_recommendations(self.user).items}, base_ids)
        self.assertEqual({item.igdb_id for item in rank_recommendations(self.user).items},
                         base_ids | {card.igdb_id for card, _ in cards})
        query.return_value = [{"id": pk, "keywords": [42]} for pk in base_ids]
        self.assertEqual(enrich_igdb_metadata(base_ids).enriched, len(base_ids))
        query.assert_called_once()
        self.assertEqual(SteamIgdbIdentity.objects.filter(status="matched").count(), len(expected_steam_keys))

    def test_external_candidates_keep_the_base_app_and_exclude_known_non_games(self):
        for app_id, raw in enumerate(("Demo", "Application", "DLC", "Tool"), 501):
            product(app_id, raw)
        cards = [
            (ExternalIgdbGame(900 + app_id, "Non-game product", None, None, (), (app_id,), None,
                              separate_product=True), None)
            for app_id in range(501, 505)
        ]
        cards.extend([
            (ExternalIgdbGame(901, "Full game", None, None, (), (501, 505), None), None),
            (ExternalIgdbGame(902, "Known non-game without external IDs", None, None, (), (), None), None),
            (ExternalIgdbGame(903, "Full game with only a demo link", None, None, (), (501,), None), None),
        ])
        results = _with_external_candidates([], cards, {501}, set(), {902})
        self.assertEqual([(item.title, item.steam_app_ids) for item in results],
                         [("Full game", (505,)), ("Full game with only a demo link", ())])

    @patch("games.services.recommendation_ranking.discover_external_candidates")
    def test_recommendations_exclude_exact_catalog_products_and_explicit_igdb_types_in_batches(self, discover):
        for igdb_id in (901, 902):
            game = new_game("Rated game", igdb_id=igdb_id)
            IgdbGameMetadata.objects.create(igdb_id=igdb_id, genres=[17], themes=[21])
            Review.objects.create(user=self.user, game=game, rating=10, comment="Fixture")
        cards = []
        for index, (raw, igdb_type) in enumerate((("Demo", "Demo"), ("Application", "Software"),
                                                  ("DLC", "DLC"), ("Tool", "Mod"))):
            for local in (True, False):
                app_id = 501 + index * 2 + local
                metadata = IgdbGameMetadata.objects.create(igdb_id=app_id, genres=[17], themes=[21])
                product(app_id, raw)
                SteamIgdbIdentity.objects.create(steam_app_id=app_id, metadata=metadata, status="matched",
                                                 last_checked=timezone.now())
                if local:
                    new_game(raw, igdb_id=app_id, steam_id=app_id)
                else:
                    card = _external_game({"id": app_id, "name": raw, "game_type": {"type": igdb_type}},
                                          include_scoring=False)
                    cards.append((card, metadata))
        discover.return_value = cards
        with CaptureQueriesContext(connection) as many_candidates:
            self.assertEqual(rank_recommendations(self.user).items, ())
        discover.return_value = cards[:1]
        with CaptureQueriesContext(connection) as one_candidate:
            self.assertEqual(rank_recommendations(self.user).items, ())
        self.assertEqual(len(many_candidates), len(one_candidate))
        type_lookups = [query for query in many_candidates if 'FROM "games_igdbgamemetadata"' in query["sql"]
                        and '"games_steamigdbidentity"' in query["sql"]]
        self.assertEqual(len(type_lookups), 0)

    def test_reverse_mapping_alone_does_not_remove_base_game_preference_signals(self):
        metadata = IgdbGameMetadata.objects.create(igdb_id=901, genres=[17], themes=[21])
        game = new_game("IGDB-only base game", igdb_id=901)
        product(501, "Application")
        SteamIgdbIdentity.objects.create(steam_app_id=501, metadata=metadata, status="matched",
                                         last_checked=timezone.now())
        Review.objects.create(user=self.user, game=game, rating=10, comment="Fixture")
        LibraryEntry.objects.create(user=self.user, game=game, status="completed")
        profile = build_user_preference_profile(self.user)
        self.assertEqual(len(profile.games), 1)
        self.assertGreater(profile.games[0].score, 0)
        self.assertEqual(profile.games[0].genres, (17,))
        self.assertEqual((profile.games[0].rating, profile.games[0].library_status), (10, "completed"))

    def test_conflicting_catalog_identity_and_unknown_matched_product_do_not_hide_games(self):
        base = new_game("Full game with inconsistent mapping", igdb_id=901)
        mixed = new_game("Full game with unresolved evidence", igdb_id=902)
        direct = new_game("Full game with direct Steam AppID", igdb_id=903, steam_id=530)
        new_game("Different catalog product", igdb_id=904, steam_id=501)
        for app_id, igdb_id, raw in ((501, 901, "Demo"), (502, 902, "Application"), (503, 902, None),
                                     (504, 903, "Demo"), (530, 903, "Game")):
            metadata, _ = IgdbGameMetadata.objects.get_or_create(igdb_id=igdb_id)
            if raw:
                product(app_id, raw)
            SteamIgdbIdentity.objects.create(steam_app_id=app_id, metadata=metadata, status="matched",
                                             last_checked=timezone.now())
        self.assertEqual({item.game_id for item in rank_local_recommendations(self.user).items},
                         {base.pk, mixed.pk, direct.pk})

    @patch("games.services.game_import.get_steam_game_by_id")
    def test_steam_libraries_and_add_use_exact_product_without_rewriting_history(self, get):
        self.client.force_login(self.user)
        for app_id, raw in enumerate(("Demo", "Application", "DLC", "Tool"), 501):
            with self.subTest(product_type=raw):
                base = new_game(f"Saved game {app_id}")
                base_entry = LibraryEntry.objects.create(user=self.user, game=base, status="completed")
                base_date = base_entry.added_at
                owned = self.own(app_id, game=base)
                product(app_id, raw)
                steam_game = self.client.get(reverse("steam_library"), {"q": owned.name}).context["page_games"][0]
                self.assertFalse(steam_game["catalog_link"])
                game_data = self.client.get(reverse("library_data")).json()["games"]
                card = next(card for card in game_data if card.get("steam_app_id") == app_id)
                self.assertIsNone(card["details_url"])
                self.assertEqual(add_catalog_game(self.user, base.pk, steam_entry=owned), (None, False))
                owned.refresh_from_db()
                self.assertEqual(owned.game_id, base.pk)
                get.reset_mock()
                get.return_value = {"steam_appid": app_id, "type": "game", "name": base.title,
                                    "developers": [base.developer], "release_date": {"date": "January 1, 2020"}}
                url = reverse("add_steam_game_to_library", args=[app_id])
                result = self.client.post(url).json()
                game = Game.objects.get(steam_id=app_id)
                self.assertTrue(result["created"])
                self.assertEqual(result["game_id"], game.pk)
                self.assertNotEqual(base.pk, game.pk)
                entry = LibraryEntry.objects.get(user=self.user, game=game)
                LibraryEntry.objects.filter(pk=entry.pk).update(status="playing")
                repeated = self.client.post(url).json()
                self.assertEqual((repeated["created"], repeated["game_id"], repeated["status"]),
                                 (False, game.pk, "playing"))
                get.assert_called_once_with(app_id)
                base_entry.refresh_from_db()
                original_date = entry.added_at
                entry.refresh_from_db()
                self.assertEqual(entry.added_at, original_date)
                self.assertEqual((base_entry.status, base_entry.added_at), ("completed", base_date))
                owned.refresh_from_db()
                self.assertEqual(owned.game_id, game.pk)
                self.assertTrue(self.client.get(reverse("steam_library"), {"q": owned.name}).context["page_games"][0]["catalog_link"])
                game_data = self.client.get(reverse("library_data")).json()["games"]
                card = next(card for card in game_data if card.get("steam_app_id") == app_id)
                self.assertEqual(card["details_url"], reverse("game_detail", args=[game.pk]))

    @patch("games.views.import_game_from_steam")
    def test_add_rejects_an_unavailable_or_incompatible_import_without_writing(self, importer):
        base = new_game("Legacy game", steam_id=511)
        owned = self.own(501, game=base)
        product(501, "Demo")
        self.client.force_login(self.user)
        url = reverse("add_steam_game_to_library", args=[501])
        for result, status in (((None, False), 404), ((base, False), 502)):
            importer.return_value = result
            self.assertEqual(self.client.post(url).status_code, status)
            owned.refresh_from_db()
            self.assertEqual(owned.game_id, base.pk)
            self.assertFalse(LibraryEntry.objects.filter(user=self.user).exists())
        self.assertEqual([call.args for call in importer.call_args_list], [(501,), (501,)])

    def test_igdb_library_resolution_requires_positive_evidence_for_an_alias(self):
        for app_id, igdb_id in ((501, 901), (502, 902), (503, 903)):
            metadata = IgdbGameMetadata.objects.create(igdb_id=igdb_id)
            SteamIgdbIdentity.objects.create(steam_app_id=app_id, metadata=metadata, status="matched",
                                             last_checked=timezone.now())
        new_game("Demo alias", steam_id=501)
        new_game("Unknown product alias", steam_id=502)
        full = new_game("Confirmed game alias", steam_id=503)
        exact = new_game("Established exact game", steam_id=504, igdb_id=904)
        product(501, "Demo")
        product(503, "Game")
        self.assertEqual(catalog_game_ids_for_igdb([901, 902, 903, 904]), {903: full.pk, 904: exact.pk})

    @patch("requests.sessions.Session.request")
    def test_shared_types_are_loaded_once_per_library_and_only_known_non_games_are_labeled(self, request):
        game = new_game("Demo title", steam_id=501)
        LibraryEntry.objects.create(user=self.user, game=game)
        self.own(501, game=game)
        self.own(502)
        product(501, "Demo")
        product(502, "game", source=Source.STORE)
        other = SteamAccount.objects.create(user=User.objects.create_user(username="second-player"), steam_id="1235")
        SteamOwnedGame.objects.create(steam_account=other, steam_app_id=501, name="Same demo")
        self.client.force_login(self.user)
        with CaptureQueriesContext(connection) as steam_queries:
            page = self.client.get(reverse("steam_library"))
        with CaptureQueriesContext(connection) as library_queries:
            games = self.client.get(reverse("library_data")).json()["games"]
        self.assertContains(page, 'class="sl-product-type">Demo</span>', count=1)
        self.assertEqual({game["steam_app_id"]: game["product_type_label"] for game in games}, {501: "Demo", 502: ""})
        for queries in (steam_queries, library_queries):
            self.assertEqual(sum('FROM "games_steamproduct"' in query["sql"] for query in queries), 1)
        self.client.force_login(other.user)
        self.assertContains(self.client.get(reverse("steam_library")), 'class="sl-product-type">Demo</span>', count=1)
        self.assertEqual(SteamProduct.objects.filter(pk=501).count(), 1)
        request.assert_not_called()
