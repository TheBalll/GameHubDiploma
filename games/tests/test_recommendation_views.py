from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, local
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import signing
from django.core.cache import cache
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from requests import HTTPError, Response, Timeout

from games.models import Game, IgdbGameMetadata, LibraryEntry, Review, SteamAccount
from games.recommendation_views import (
    ADD_TOKEN_MAX_AGE, ADD_TOKEN_SALT, DETAIL_TOKEN_MAX_AGE, DETAIL_TOKEN_SALT, LIBRARY_REVISION_HEADER,
)
from games.services.library_entries import add_igdb_recommendation

from .test_catalog_identity import confirmed


@override_settings(CACHES={
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "recommendation-view-tests"},
})
class RecommendationViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("recommendation-player")
        cls.other = User.objects.create_user("recommendation-other")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.client.force_login(self.user)
        api_patcher = patch("games.services.igdb_recommendation_candidates.query_igdb", return_value=[])
        self.api = api_patcher.start()
        self.addCleanup(api_patcher.stop)
        transport_patcher = patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP"))
        transport = transport_patcher.start()
        self.addCleanup(transport_patcher.stop)
        self.addCleanup(transport.assert_not_called)

    def game(self, title, igdb_id=None, **fields):
        return Game.objects.create(title=title, igdb_id=igdb_id, release_year=2020, developer="Test Studio", **fields)

    def signals(self, similar=None):
        for igdb_id, title in ((101, "Seed Game"), (102, "Second Seed")):
            game = self.game(title, igdb_id)
            Review.objects.create(user=self.user, game=game, rating=10)
            IgdbGameMetadata.objects.create(
                igdb_id=igdb_id, genres=[31], themes=[41], similar_games=similar if igdb_id == 101 else [],
            )

    def recommendations(self):
        return self.client.get(reverse("recommendation_data"))

    def token(self, igdb_id, user=None, steam_app_ids=()):
        return signing.dumps([(user or self.user).pk, igdb_id, steam_app_ids], salt=ADD_TOKEN_SALT)

    def details_url(self, igdb_id, ticket=None, *, steam_app_ids=()):
        if ticket is None:
            ticket = signing.dumps([self.user.pk, igdb_id, steam_app_ids], salt=DETAIL_TOKEN_SALT)
        return reverse("recommended_igdb_details", args=[igdb_id], query={"ticket": ticket})

    def test_home_renders_the_section_without_loading_recommendations(self):
        with patch("games.recommendation_views.rank_recommendations") as rank:
            page = self.client.get(reverse("home"))
        rank.assert_not_called()
        self.assertContains(page, reverse("recommendation_data"))
        self.assertContains(page, "recommendations.js?v=match-explanation")
        self.assertContains(page, "Loading recommendations")
        guest = Client().get(reverse("home"))
        self.assertContains(guest, "Sign In for Recommendations")
        self.assertNotContains(guest, "recommendations.js")

    def test_endpoints_require_login_and_enforce_http_methods(self):
        guest = Client()
        read = reverse("recommendation_data")
        add = reverse("add_recommended_igdb_game", args=[201])
        self.assertEqual(guest.get(read).status_code, 401)
        self.assertEqual(guest.post(add).status_code, 401)
        self.assertEqual(self.client.post(read).status_code, 405)
        self.assertEqual(self.client.get(add).status_code, 405)
        self.api.assert_not_called()

    def test_recommendations_reject_a_restored_page_from_another_account(self):
        url = reverse("recommendation_data")
        with patch("games.recommendation_views.rank_recommendations") as rank:
            response = self.client.get(url, headers={"X-GameHub-Account": str(self.other.pk)})
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("items", response.json())
        rank.assert_not_called()
        own = self.client.get(url, headers={"X-GameHub-Account": str(self.user.pk)})
        self.assertEqual(own.status_code, 200)

    def test_returning_home_revalidates_current_account_without_ranking_when_library_unchanged(self):
        url = reverse("recommendation_data")
        headers = {"X-GameHub-Account": str(self.user.pk)}
        game = self.game("Catalog game", 201)
        game_url = reverse("game_detail", args=[game.pk])
        initial = self.client.get(url, headers=headers)
        self.assertIn(game_url, [item["game_url"] for item in initial.json()["items"]])
        headers[LIBRARY_REVISION_HEADER] = initial[LIBRARY_REVISION_HEADER]
        LibraryEntry.objects.create(user=self.other, game=game)

        with patch("games.recommendation_views.rank_recommendations") as rank:
            response = self.client.get(url, headers=headers)
            self.assertEqual(response.status_code, 204)
            self.assertEqual(response.content, b"")
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(response[LIBRARY_REVISION_HEADER], initial[LIBRARY_REVISION_HEADER])
            rank.assert_not_called()

        add = self.client.post(reverse("add_to_library", args=[game.pk]), HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertTrue(add.json()["created"])
        refreshed = self.client.get(url, headers=headers)
        self.assertEqual(refreshed.status_code, 200)
        self.assertNotEqual(refreshed[LIBRARY_REVISION_HEADER], initial[LIBRARY_REVISION_HEADER])
        self.assertNotIn(game_url, [item["game_url"] for item in refreshed.json()["items"]])
        self.api.assert_not_called()

    def test_returning_home_revalidates_after_review_and_steam_activity(self):
        url = reverse("recommendation_data")
        seed = self.game("Rated game", 201)
        candidate = self.game("Steam candidate", 202, steam_id=902)
        candidate_url = reverse("game_detail", args=[candidate.pk])
        review = Review.objects.create(user=self.user, game=seed, rating=7)
        self.addCleanup(self.api.assert_not_called)
        headers = {"X-GameHub-Account": str(self.user.pk)}

        def revalidate(expected_status):
            response = self.client.get(url, headers=headers)
            self.assertEqual(response.status_code, expected_status)
            if expected_status == 200:
                self.assertNotEqual(response[LIBRARY_REVISION_HEADER], headers.get(LIBRARY_REVISION_HEADER))
                headers[LIBRARY_REVISION_HEADER] = response[LIBRARY_REVISION_HEADER]
                return {item["game_url"] for item in response.json()["items"]}

        self.assertIn(candidate_url, revalidate(200))
        Review.objects.create(user=self.other, game=seed, rating=7)
        revalidate(204)

        edit = reverse("edit_review", args=[review.pk])
        self.assertEqual(self.client.post(edit, {"rating": 9, "comment": "Improved rating"}).status_code, 302)
        self.assertIn(candidate_url, revalidate(200))
        self.assertEqual(self.client.post(edit, {"rating": 9, "comment": "Edited text only"}).status_code, 302)
        revalidate(204)

        account = SteamAccount.objects.create(user=self.user, steam_id="76561198000001009")
        revalidate(204)
        sync_url = reverse("steam_sync_library")
        for playtime in (90, 180):
            SteamAccount.objects.filter(pk=account.pk).update(next_sync_allowed_at=None)
            with patch("games.services.steam_sync.get_owned_games", return_value=[
                {"appid": 902, "name": candidate.title, "playtime_forever": playtime},
            ]):
                sync = self.client.post(sync_url, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(sync.json()["outcome"], "success")
            self.assertNotIn(candidate_url, revalidate(200))
            revalidate(204)

        self.assertEqual(self.client.post(reverse("steam_disconnect"), {"connection_id": account.pk}).status_code, 302)
        self.assertIn(candidate_url, revalidate(200))

    def test_personalized_results_use_names_match_scores_and_signed_external_targets(self):
        self.signals(similar=[203])
        local = self.game("Local Game", 201, genre="Adventure")
        IgdbGameMetadata.objects.create(igdb_id=201, genres=[31], themes=[41])
        self.api.side_effect = [
            [{"id": 202}],
            [{"id": 202, "name": "External Game", "summary": "Cached game description.",
              "genres": [{"id": 31, "name": "Adventure"}],
              "themes": [{"id": 41, "name": "Fantasy"}]},
             {"id": 203, "name": "Similar Game", "themes": [41]}],
        ]

        response = self.recommendations()

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("private", response["Cache-Control"])
        body = response.json()
        self.assertEqual(body["mode"], "personalized")
        items = {item["title"]: item for item in body["items"]}
        self.assertEqual(items["Local Game"]["game_url"], reverse("game_detail", args=[local.pk]))
        self.assertEqual(items["Local Game"]["add_url"], reverse("add_to_library", args=[local.pk]))
        self.assertEqual(items["Local Game"]["match_score"], 73)
        self.assertEqual(items["External Game"]["match_score"], 73)
        self.assertEqual(items["External Game"]["source"], "external")
        named_reason = "Matches your preferred genres (Adventure) and themes (Fantasy)."
        self.assertEqual(items["Local Game"]["reason"], named_reason)
        self.assertEqual(items["External Game"]["reason"], named_reason)
        self.assertEqual(items["Similar Game"]["reason"], "Matches your preferred themes (Fantasy). Similar to Seed Game.")
        self.assertIsNone(items["Similar Game"]["match_score"])
        self.assertEqual(
            signing.loads(items["External Game"]["add_token"], salt=ADD_TOKEN_SALT), [self.user.pk, 202, []],
        )
        self.assertFalse(Game.objects.filter(igdb_id__in=[202, 203]).exists())
        self.assertFalse(LibraryEntry.objects.exists())
        self.assertEqual(self.api.call_count, 2)

        local_page = self.client.get(items["Local Game"]["game_url"])
        self.assertContains(local_page, '<h1 id="game-details-title">Local Game</h1>')
        with patch("games.services.igdb_recommendation_candidates.get_game_by_id", side_effect=Timeout()) as fetch:
            with CaptureQueriesContext(connection) as queries:
                details = self.client.get(items["External Game"]["game_url"])
            fetch.assert_not_called()
        self.assertContains(details, '<h1 id="game-details-title">External Game</h1>')
        self.assertContains(details, "Cached game description.")
        self.assertContains(details, "Back to Recommendations")
        self.assertContains(details, 'id="addToLibraryForm"')
        self.assertContains(details, 'class="add-library-btn"')
        self.assertContains(details, reverse("add_recommended_igdb_game", args=[202]))
        self.assertNotContains(details, "To save this game")
        self.assertEqual(signing.loads(details.context["recommendation_add_token"], salt=ADD_TOKEN_SALT),
                         [self.user.pk, 202, []])
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertFalse(Game.objects.filter(igdb_id=202).exists())
        self.assertFalse(IgdbGameMetadata.objects.filter(igdb_id=202).exists())
        self.assertFalse(LibraryEntry.objects.exists())

    @patch("games.services.igdb_recommendation_candidates.get_game_by_id")
    def test_details_reuse_existing_catalog_identity_without_writes_or_fetches(self, fetch):
        direct = self.game("Already in catalog", 301)
        alias = self.game("Confirmed Steam catalog game", steam_id=901)
        confirmed(901, 302)
        for igdb_id, game in ((301, direct), (302, alias)):
            self.assertRedirects(self.client.get(self.details_url(igdb_id)), reverse("game_detail", args=[game.pk]))
        fetch.assert_not_called()
        alias.refresh_from_db()
        self.assertIsNone(alias.igdb_id)
        self.assertEqual(Game.objects.count(), 2)

        self.game("Unverified Steam alias", steam_id=902)
        confirmed(902, 303, full_game=False)
        fetch.return_value = {"id": 303, "name": "IGDB preview"}
        response = self.client.get(self.details_url(303))
        self.assertContains(response, '<h1 id="game-details-title">IGDB preview</h1>')
        self.assertFalse(Game.objects.filter(igdb_id=303).exists())
        fetch.assert_called_once_with(303)

    @patch("games.services.igdb_recommendation_candidates.get_game_by_id")
    def test_cold_details_validate_identity_cache_metadata_and_allow_explicit_add(self, fetch):
        fetch.return_value = {"id": 401, "name": "Fresh preview", "summary": "Details fetched once."}
        url = self.details_url(401)
        page = self.client.get(url)
        self.assertContains(page, "Details fetched once.")
        self.assertContains(self.client.get(url), "Details fetched once.")
        fetch.assert_called_once_with(401)
        self.assertFalse(Game.objects.exists())
        self.assertFalse(IgdbGameMetadata.objects.exists())
        add = page.context["recommendation_add_url"]
        token = page.context["recommendation_add_token"]
        with patch("games.services.game_import.get_game_by_id", return_value=fetch.return_value) as import_fetch:
            result = self.client.post(add, {"token": token})
            self.assertEqual(result.status_code, 200)
            self.assertTrue(result.json()["created"])
            entry = LibraryEntry.objects.get()
            local = reverse("game_detail", args=[entry.game_id])
            self.assertEqual(result.json()["details_url"], local)
            self.assertEqual(entry.status, LibraryEntry._meta.get_field("status").get_default())
            entry.status = "completed"
            entry.save(update_fields=["status"])
            reviewed = Review.objects.create(user=self.user, game=entry.game, rating=9)
            repeated = self.client.post(add, {"token": token}).json()
            self.assertFalse(repeated["created"])
            self.assertEqual(repeated["details_url"], local)
            import_fetch.assert_called_once_with(401)
        self.assertEqual(LibraryEntry.objects.values_list("status", "added_at").get(), ("completed", entry.added_at))
        reviewed.refresh_from_db()
        self.assertEqual(reviewed.rating, 9)
        self.assertEqual(Game.objects.filter(igdb_id=401).count(), 1)
        self.assertEqual(LibraryEntry.objects.filter(user=self.user, game__igdb_id=401).count(), 1)
        self.assertRedirects(self.client.get(url), local)
        self.assertContains(self.client.get(local), "In My Library")

    @patch("games.services.igdb_recommendation_candidates.get_game_by_id")
    def test_details_status_is_read_only_scoped_and_skips_provider(self, fetch):
        url = self.details_url(410)
        headers = {"Accept": "application/json"}
        self.assertEqual(self.client.get(url, headers=headers).json(), {"saved": False, "details_url": None})
        game = self.game("Catalog game saved meanwhile", 410)
        LibraryEntry.objects.create(user=self.other, game=game)
        self.assertEqual(self.client.get(url, headers=headers).json(), {"saved": False, "details_url": None})
        LibraryEntry.objects.create(user=self.user, game=game)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, headers=headers)
        self.assertEqual(response.json(), {"saved": True, "details_url": reverse("game_detail", args=[game.pk])})
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertIn("Accept", response.headers["Vary"])
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in queries))
        self.assertEqual(self.client.get(self.details_url(410, "invalid"), headers=headers).status_code, 403)
        fetch.assert_not_called()

    @patch("games.services.igdb_recommendation_candidates.get_game_by_id", return_value={"id": 401, "name": "Preview"})
    @patch("games.services.game_import.get_game_by_id")
    def test_preview_add_keeps_signed_steam_hints_and_requires_csrf(self, import_fetch, _):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.user)
        page = browser.get(self.details_url(401, steam_app_ids=(991,)))
        data = {"token": page.context["recommendation_add_token"]}
        self.assertEqual(signing.loads(data["token"], salt=ADD_TOKEN_SALT), [self.user.pk, 401, [991]])
        action = page.context["recommendation_add_url"]
        self.assertEqual(Client().post(action, data).status_code, 401)
        self.assertEqual(browser.post(action, data).status_code, 403)
        game = self.game("Unverified Steam game", steam_id=991)
        csrf = browser.cookies["csrftoken"].value
        self.assertEqual(browser.post(action, data, HTTP_X_CSRFTOKEN=csrf).status_code, 409)
        confirmed(991, 401)
        added = browser.post(action, data, HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(added.json()["details_url"], reverse("game_detail", args=[game.pk]))
        self.assertEqual(LibraryEntry.objects.get().game_id, game.pk)
        self.assertEqual(Game.objects.count(), 1)
        import_fetch.assert_not_called()

    @patch("games.services.igdb_recommendation_candidates.get_game_by_id")
    def test_details_reject_invalid_expired_and_add_only_tickets(self, fetch):
        other_user = signing.dumps([self.other.pk, 401, []], salt=DETAIL_TOKEN_SALT)
        wrong_id = signing.dumps([self.user.pk, 402, []], salt=DETAIL_TOKEN_SALT)
        for ticket in ("", "tampered", other_user, wrong_id, self.token(401)):
            self.assertContains(self.client.get(self.details_url(401, ticket)), "Recommendation link unavailable",
                                status_code=403)
        with patch("django.core.signing.time.time", return_value=100):
            old_url = self.details_url(401)
        with patch("django.core.signing.time.time", return_value=100 + DETAIL_TOKEN_MAX_AGE + 1):
            self.assertEqual(self.client.get(old_url).status_code, 403)
        self.assertEqual(Client().get(self.details_url(401)).status_code, 302)
        self.assertEqual(self.client.post(self.details_url(401)).status_code, 405)
        fetch.assert_not_called()

    @patch("games.services.igdb_recommendation_candidates.get_game_by_id")
    def test_details_handle_missing_invalid_or_temporarily_unavailable_metadata(self, fetch):
        limited = Response()
        limited.status_code = 429
        limited.headers["Retry-After"] = "90"
        fetch.side_effect = [None, {"id": 499, "name": "Wrong game"}, HTTPError(response=limited)]
        for igdb_id, code, message in (
            (401, 404, "Game not found"),
            (402, 503, "Game details temporarily unavailable"),
            (403, 503, "Game details temporarily unavailable"),
        ):
            for _ in range(2):
                self.assertContains(self.client.get(self.details_url(igdb_id)), message, status_code=code)
        self.assertIn(self.client.get(self.details_url(403))["Retry-After"], {"89", "90"})
        self.assertEqual(fetch.call_count, 3)
        self.assertFalse(Game.objects.exists())

    def test_reason_uses_strongest_net_contribution_and_avoids_claims_from_one_match(self):
        for igdb_id, genre in ((101, 11), (102, 12), (103, 12)):
            source = self.game(f"Reviewed Game {igdb_id}", igdb_id)
            Review.objects.create(user=self.user, game=source, rating=10)
            IgdbGameMetadata.objects.create(igdb_id=igdb_id, genres=[genre], themes=[21])
        strongest = self.game("Genre and theme", 201)
        IgdbGameMetadata.objects.create(igdb_id=201, genres=[11], themes=[21])
        singleton = self.game("One supported genre", 202)
        IgdbGameMetadata.objects.create(igdb_id=202, genres=[11])

        response = self.recommendations()

        self.assertEqual(response.status_code, 200)
        items = {item["title"]: item for item in response.json()["items"]}
        self.assertEqual(items[strongest.title]["reason"], "Shares a theme with Reviewed Game 101.")
        self.assertIsNone(items[singleton.title]["match_score"])
        self.assertEqual(items[singleton.title]["reason"], "Shares a genre with Reviewed Game 101.")
        self.api.assert_called_once()

    def test_reason_names_the_history_game_supporting_the_most_positive_contributions(self):
        for igdb_id, title, theme in ((101, "Genre source", 22), (102, "Genre and theme source", 21),
                                      (103, "Second combined source", 21)):
            source = self.game(title, igdb_id)
            Review.objects.create(user=self.user, game=source, rating=10)
            IgdbGameMetadata.objects.create(igdb_id=igdb_id, genres=[11], themes=[theme])
        self.game("Local candidate", 201)
        IgdbGameMetadata.objects.create(igdb_id=201, genres=[11], themes=[21])

        [item] = self.recommendations().json()["items"]

        self.assertEqual(item["reason"], "Shares a genre and a theme with Genre and theme source.")

    def test_reason_uses_game_mode_name_from_the_existing_candidate_batch(self):
        for igdb_id in (101, 102):
            source = self.game("Reviewed game", igdb_id)
            Review.objects.create(user=self.user, game=source, rating=10)
            IgdbGameMetadata.objects.create(igdb_id=igdb_id, game_modes=[31])
        self.api.side_effect = [[{"id": 201}], [{
            "id": 201, "name": "External game", "game_modes": [{"id": 31, "name": "Co-operative"}],
        }]]

        [item] = self.recommendations().json()["items"]

        self.assertEqual(item["reason"], "Matches your preferred game modes (Co-operative).")
        self.assertIsNone(item["match_score"])
        self.assertEqual(self.api.call_count, 2)

    def test_general_empty_user_isolation_and_exclusion(self):
        catalog = self.game("Catalog Game", 201)
        LibraryEntry.objects.create(user=self.user, game=catalog)
        first = self.recommendations()
        self.assertEqual(first.json(), {"mode": "general", "items": []})
        self.client.force_login(self.other)
        response = self.client.get(reverse("recommendation_data"), {"user": self.user.pk})
        self.assertEqual(response.json()["mode"], "general")
        [item] = response.json()["items"]
        self.assertEqual(item["title"], catalog.title)
        self.assertIsNone(item["match_score"])
        self.assertIsNone(item["reason"])
        self.api.assert_not_called()

    def test_igdb_failure_returns_local_cards(self):
        self.signals()
        local = self.game("Local Game", 201)
        IgdbGameMetadata.objects.create(igdb_id=201, genres=[31])
        self.api.side_effect = Timeout()
        response = self.recommendations()
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["title"] for item in response.json()["items"]], [local.title])
        self.api.assert_called_once()

    def test_local_add_reuses_existing_endpoint_and_preserves_status_and_date_on_repeat(self):
        catalog = self.game("Catalog Game")
        url = reverse("add_to_library", args=[catalog.pk])
        first = self.client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertTrue(first.json()["created"])
        entry = LibraryEntry.objects.get(user=self.user, game=catalog)
        self.assertTrue(timezone.is_aware(entry.added_at))
        entry.status = "completed"
        entry.save(update_fields=["status"])
        second = self.client.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertFalse(second.json()["created"])
        self.assertEqual(LibraryEntry.objects.filter(game=catalog).count(), 1)
        self.assertEqual(LibraryEntry.objects.get(pk=entry.pk).status, "completed")
        self.assertEqual(LibraryEntry.objects.get(pk=entry.pk).added_at, entry.added_at)
        self.api.assert_not_called()

    @patch("games.services.game_import.get_game_by_id")
    def test_external_add_uses_verified_details_and_repeat_add_needs_no_api(self, get_game):
        get_game.return_value = {"id": 201, "name": "Verified Title", "genres": [{"name": "Adventure"}]}
        url = reverse("add_recommended_igdb_game", args=[201])
        data = {"token": self.token(201), "title": "Untrusted Title", "user": self.other.pk, "rating": 10}
        self.assertTrue(self.client.post(url, data).json()["created"])
        entry = LibraryEntry.objects.get(user=self.user, game__igdb_id=201)
        original_date = entry.added_at
        self.assertTrue(timezone.is_aware(original_date))
        LibraryEntry.objects.filter(pk=entry.pk).update(status="completed")
        second = self.client.post(url, data)
        self.assertFalse(second.json()["created"])
        entry.refresh_from_db()
        self.assertEqual(entry.status, "completed")
        self.assertEqual(entry.added_at, original_date)
        get_game.assert_called_once_with(201)
        [game] = Game.objects.filter(igdb_id=201)
        self.assertEqual(game.title, "Verified Title")
        self.assertEqual(list(LibraryEntry.objects.filter(game=game).values_list("user_id", flat=True)), [self.user.pk])
        self.assertFalse(Review.objects.exists())
        self.assertEqual(self.api.call_count, 0)

    @patch("games.services.game_import.get_game_by_id")
    def test_external_add_reuses_catalog_alias_with_confirmed_identity(self, get_game):
        game = self.game("Steam Catalog Game", steam_id=401)
        confirmed(401, 201)
        url = reverse("add_recommended_igdb_game", args=[201])
        self.assertTrue(self.client.post(url, {"token": self.token(201)}).json()["created"])
        self.assertEqual(LibraryEntry.objects.get(user=self.user).game_id, game.pk)
        self.assertEqual(list(Game.objects.filter(igdb_id=201).values_list("pk", flat=True)), [game.pk])
        get_game.assert_not_called()

    @patch("games.services.game_import.get_game_by_id")
    def test_external_add_reuses_catalog_game_created_after_recommendation(self, get_game):
        token = self.token(201, steam_app_ids=(401,))
        game = self.game("Recently imported catalog game", steam_id=401)
        confirmed(401, 201)
        url = reverse("add_recommended_igdb_game", args=[201])
        response = self.client.post(url, {"token": token, "steam_app_ids": [402]})
        self.assertTrue(response.json()["created"])
        self.assertEqual(LibraryEntry.objects.get(user=self.user).game_id, game.pk)
        self.assertEqual(Game.objects.count(), 1)
        get_game.assert_not_called()

    @patch("games.services.game_import.get_game_by_id")
    def test_signed_steam_hint_alone_cannot_link_a_catalog_game(self, get_game):
        token = self.token(201, steam_app_ids=(401,))
        game = self.game("Unverified catalog game", steam_id=401)
        response = self.client.post(reverse("add_recommended_igdb_game", args=[201]), {"token": token})
        self.assertEqual(response.status_code, 409)
        self.assertFalse(LibraryEntry.objects.exists())
        game.refresh_from_db()
        self.assertIsNone(game.igdb_id)
        get_game.assert_not_called()

    @patch("games.services.game_import.get_game_by_id")
    def test_invalid_tampered_or_expired_external_targets_are_rejected(self, get_game):
        url = reverse("add_recommended_igdb_game", args=[201])
        for token in ("", "invalid", self.token(202), self.token(201, self.other)):
            self.assertEqual(self.client.post(url, {"token": token}).status_code, 403)
        for invalid in (0, 2**63):
            bad_url = reverse("add_recommended_igdb_game", args=[invalid])
            self.assertEqual(self.client.post(bad_url).status_code, 400)
        with patch("django.core.signing.time.time", return_value=100):
            expired = self.token(201)
        with patch("django.core.signing.time.time", return_value=100 + ADD_TOKEN_MAX_AGE + 1):
            self.assertEqual(self.client.post(url, {"token": expired}).status_code, 403)
        get_game.assert_not_called()
        self.assertFalse(Game.objects.exists())

    @patch("games.services.game_import.get_game_by_id")
    def test_external_add_handles_missing_wrong_identity_timeout_and_rate_limit(self, get_game):
        url = reverse("add_recommended_igdb_game", args=[201])
        token = {"token": self.token(201)}
        get_game.return_value = None
        self.assertEqual(self.client.post(url, token).status_code, 404)
        get_game.return_value = {"id": 202, "name": "Wrong Game"}
        self.assertEqual(self.client.post(url, token).status_code, 503)
        limited = Response()
        limited.status_code = 429
        limited.headers["Retry-After"] = "90"
        for error in (Timeout(), HTTPError(response=limited)):
            get_game.side_effect = error
            response = self.client.post(url, token)
            self.assertEqual(response.status_code, 503)
            if isinstance(error, HTTPError):
                self.assertEqual(response["Retry-After"], "90")
        self.assertFalse(Game.objects.exists())
        self.assertFalse(LibraryEntry.objects.exists())

    @patch("games.services.game_import.get_game_by_id", return_value={"id": 201, "name": "Verified Title"})
    def test_add_endpoints_enforce_csrf(self, get_game):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.user)
        browser.get(reverse("home"))
        cookie = browser.cookies["csrftoken"].value
        catalog = self.game("Catalog Game")
        local_url = reverse("add_to_library", args=[catalog.pk])
        external_url = reverse("add_recommended_igdb_game", args=[201])
        data = {"token": self.token(201)}
        self.assertEqual(browser.post(local_url).status_code, 403)
        self.assertEqual(browser.post(external_url, data).status_code, 403)
        get_game.assert_not_called()
        self.assertEqual(browser.post(local_url, HTTP_X_CSRFTOKEN=cookie).status_code, 302)
        self.assertEqual(browser.post(external_url, data, HTTP_X_CSRFTOKEN=cookie).status_code, 200)


class ConcurrentLibraryAddTests(TransactionTestCase):
    def run_in_parallel(self, add):
        def worker():
            try:
                return add()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker) for _ in range(2)]
            return [future.result(timeout=10) for future in futures]

    def test_simultaneous_local_adds_save_one_entry(self):
        player = User.objects.create_user("parallel-player")
        game = Game.objects.create(title="Catalog Game", release_year=2020)
        url = reverse("add_to_library", args=[game.pk])
        now = timezone.now()
        workers = [(Client(), now - timedelta(seconds=offset)) for offset in (1, 2)]
        for browser, _ in workers:
            browser.force_login(player)
        barrier = Barrier(2)
        clock = local()

        def add():
            browser, expected_date = workers.pop()
            clock.now = expected_date
            connection = connections["default"]
            connection.ensure_connection()
            barrier.wait(timeout=5)
            response = browser.post(url, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            self.assertEqual(response.status_code, 200)
            return response.json()["created"], id(connection.connection), expected_date

        with patch("django.utils.timezone.now", side_effect=lambda: clock.now):
            outcomes = self.run_in_parallel(add)
        self.assertEqual(len({connection_id for _, connection_id, _ in outcomes}), 2)
        self.assertCountEqual([created for created, _, _ in outcomes], [True, False])
        [creation_date] = [date for created, _, date in outcomes if created]
        [entry] = LibraryEntry.objects.all()
        self.assertEqual(entry.added_at, creation_date)

    def test_simultaneous_external_adds_save_one_game_and_entry(self):
        player = User.objects.create_user("parallel-external-player")
        barrier = Barrier(2)

        def fetch(igdb_id):
            barrier.wait(timeout=5)
            return {"title": "Verified Game", "release_year": 2020}

        with patch("games.services.library_entries.fetch_igdb_game_defaults", side_effect=fetch):
            outcomes = self.run_in_parallel(lambda: add_igdb_recommendation(player, 201))

        self.assertCountEqual([created for _, created in outcomes], [True, False])
        self.assertEqual(Game.objects.filter(igdb_id=201).count(), 1)
        [entry] = LibraryEntry.objects.all()
        self.assertTrue(timezone.is_aware(entry.added_at))
        for returned_entry, _ in outcomes:
            self.assertEqual(returned_entry.pk, entry.pk)
            self.assertEqual(returned_entry.added_at, entry.added_at)
