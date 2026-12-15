import sqlite3
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import OperationalError, connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from games.models import (
    CompatibilityConsent, FriendRequest, Game, IgdbFeatureName, IgdbGameMetadata, LibraryEntry, Review,
    SteamAccount, SteamProduct,
)
from games.services.compatibility_access import change_sharing, update_sharing_mode
from games.services.compatibility_profile import build_compatibility_profiles
from games.services.steam_products import save_steam_product


LOCAL = {"HTTP_HOST": "localhost"}


@override_settings(DEBUG=True)
class CompatibilityDataTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.first = User.objects.create_user(username="comparison-first", email="private-a@example.test")
        cls.second = User.objects.create_user(username="comparison-second", email="private-b@example.test")
        cls.third = User.objects.create_user(username="comparison-third")
        for participant in (cls.first, cls.second):
            update_sharing_mode(participant.pk, "individual")
        cls.friendship = FriendRequest.objects.create(sender=cls.first, receiver=cls.second, status="accepted")
        cls.games = Game.objects.bulk_create([
            Game(title=f"Shared game {index:02}", igdb_id=1000 + index, release_year=2025) for index in range(14)
        ])
        for game in cls.games[:3]:
            IgdbGameMetadata.objects.create(igdb_id=game.igdb_id, genres=[17], themes=[37], game_modes=[57])
        IgdbFeatureName.objects.create(kind="genres", igdb_id=17, name="Adventure", observed_at=timezone.now())
        IgdbFeatureName.objects.create(kind="game_modes", igdb_id=57, name="Co-op", observed_at=timezone.now())
        for participant in (cls.first, cls.second):
            LibraryEntry.objects.bulk_create([
                LibraryEntry(user=participant, game=game, status="playing") for game in cls.games
            ])
            Review.objects.bulk_create([
                Review(user=participant, game=game, rating=8, comment="review text outside comparison")
                for game in cls.games[:3]
            ])

    def setUp(self):
        guard = self.settings(COMPATIBILITY_DEMO_USER_IDS={self.first.pk, self.second.pk, self.third.pk})
        guard.enable()
        self.addCleanup(guard.disable)
        self.client.force_login(self.first)
        self.data_url = reverse("compatibility_data", args=[self.second.pk])
        self.page_url = reverse("compatibility_details", args=[self.second.pk])
        self.profile_url = reverse("public_profile", args=[self.second.pk])

    def allow_both(self):
        change_sharing(self.first.pk, self.second.pk, "allow")
        change_sharing(self.second.pk, self.first.pk, "allow")

    def data(self, **params):
        return self.client.get(self.data_url, params, **LOCAL)

    def test_common_games_without_javascript_still_require_consent(self):
        self.assertEqual(self.client.get(self.page_url, {"common_page": 1}, **LOCAL).status_code, 403)
        self.allow_both()
        self.assertContains(self.client.get(self.page_url, {"common_page": 1}, **LOCAL), "Next games")
        self.assertContains(self.client.get(self.page_url, {"common_page": 2}, **LOCAL), "Previous games")
        self.assertEqual(self.client.get(self.page_url, {"common_page": 0}, **LOCAL).status_code, 404)

    def test_details_and_read_only_data_expose_only_shared_results_and_paginate(self):
        self.allow_both()
        profile = self.client.get(self.profile_url, **LOCAL)
        self.assertContains(profile, self.page_url)
        self.assertIn("no-store", profile["Cache-Control"])
        details = self.client.get(self.page_url, **LOCAL)
        self.assertContains(details, "Gaming Compatibility")
        self.assertContains(details, self.data_url)
        self.assertNotContains(details, "data-steam-bootstrap")
        self.assertIn("no-store", details["Cache-Control"])
        self.assertEqual(details["Referrer-Policy"], "same-origin")
        with CaptureQueriesContext(connection) as captured:
            response = self.data()
        self.assertEqual(response.status_code, 200)
        content = response.json()
        self.assertEqual((content["compatibility_score"], content["data_coverage"]), (100, 100))
        self.assertEqual(content["shared_interests"]["genres"], {"count": 1, "names": ["Adventure"]})
        self.assertEqual(content["shared_interests"]["themes"], {"count": 1, "names": []})
        for private in (self.first.email, self.second.email, "review text outside comparison", "playtime_minutes"):
            self.assertNotContains(response, private)
        self.assertTrue(all(query["sql"].lstrip().upper().startswith("SELECT") for query in captured))
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(content["common_games_count"], 14)
        page = self.client.get(content["pagination"]["next_url"], **LOCAL).json()
        combined = content["common_games"] + page["common_games"]
        self.assertEqual(len({game["key"] for game in combined}), 14)
        self.assertEqual([game["details_url"] for game in combined], [
            reverse("game_detail", args=[game.pk]) for game in self.games
        ])
        self.assertIsNone(page["pagination"]["next_url"])

    def test_permissions_are_rechecked_before_querying_and_before_serializing(self):
        with patch("games.compatibility_views.build_compatibility_profiles") as load:
            for expected, client, headers in (
                (404, Client(), LOCAL), (403, self.client, LOCAL),
                (404, self.client, {**LOCAL, "HTTP_X_GAMEHUB_ACCOUNT": str(self.third.pk)}),
            ):
                denied = client.get(self.data_url, **headers)
                self.assertEqual(denied.status_code, expected)
                self.assertNotIn("components", denied.json())
            load.assert_not_called()
        self.assertEqual(self.client.get(self.page_url, **LOCAL).status_code, 403)
        self.assertNotContains(self.client.get(self.profile_url, **LOCAL), f'href="{self.page_url}"')
        self.allow_both()

        def loaded_before_revocation(*args, **kwargs):
            data = build_compatibility_profiles(*args, **kwargs)
            CompatibilityConsent.objects.filter(friendship=self.friendship, user=self.second).delete()
            return data

        with patch("games.compatibility_views.build_compatibility_profiles", side_effect=loaded_before_revocation):
            denied = self.data()
        self.assertEqual(denied.status_code, 403)
        self.assertNotIn("common_games", denied.json())
        self.assertIn("no-store", denied.headers["Cache-Control"])
        self.allow_both()
        change_sharing(self.second.pk, self.first.pk, "block")
        self.assertEqual(self.data(page=2).status_code, 403)
        self.assertEqual(self.client.get(self.page_url, **LOCAL).status_code, 403)
        self.client.post(reverse("remove_friend", args=[self.second.pk]), **LOCAL)
        self.assertEqual(self.data().status_code, 403)

    def test_updates_rating_status_and_synced_steam_data_on_the_next_read(self):
        self.allow_both()
        first_score = self.data().json()
        review = Review.objects.get(user=self.first, game=self.games[0])
        self.client.post(reverse("edit_review", args=[review.pk]), {"rating": 1, "comment": "Updated"}, **LOCAL)
        self.client.post(reverse("edit_library_entry", args=[self.games[0].pk]), {"status": "dropped"}, **LOCAL)
        changed = self.data().json()
        self.assertLess(changed["compatibility_score"], first_score["compatibility_score"])
        self.assertLess(next(item["score"] for item in changed["components"] if item["kind"] == "ratings"), 100)

        SteamAccount.objects.create(user=self.first, steam_id="76561198000001242")
        for app_id in (2001, 2002, 2003):
            save_steam_product(app_id, "game", SteamProduct.Source.CATALOG, timezone.now())
        with patch("games.services.steam_sync.get_owned_games", return_value=[
            {"appid": app, "name": f"Steam fixture {app}", "playtime_forever": 120} for app in (2001, 2002, 2003)
        ]):
            sync = self.client.post(reverse("steam_sync_library"), HTTP_X_REQUESTED_WITH="XMLHttpRequest", **LOCAL)
        self.assertEqual(sync.json()["outcome"], "success")
        after = self.data().json()
        self.assertAlmostEqual(next(item["score"] for item in after["components"] if item["kind"] == "common_games"),
                               100 * 14 / 17)
        self.assertLess(after["compatibility_score"], changed["compatibility_score"])

    def test_insufficient_invalid_page_and_busy_responses_have_distinct_contracts(self):
        self.allow_both()
        self.assertEqual(self.data(page="0").status_code, 400)
        self.assertEqual(self.data(page="10").status_code, 400)
        self.assertEqual(self.data(user_id=self.third.pk).status_code, 400)
        self.assertEqual(self.client.post(self.data_url, **LOCAL).status_code, 405)
        LibraryEntry.objects.filter(user=self.first).delete()
        Review.objects.filter(user=self.first).delete()
        response = self.data().json()
        self.assertIsNone(response["compatibility_score"])
        self.assertEqual(response["data_coverage"], 0)
        self.assertEqual(response["common_games"], [])
        self.assertFalse(response["sufficient_data"])

        sql_error = sqlite3.OperationalError("isolated fixture lock")
        sql_error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        error = OperationalError("private detail")
        error.__cause__ = sql_error
        with patch("games.compatibility_views.build_compatibility_profiles", side_effect=error):
            busy = self.data()
        self.assertEqual(busy.status_code, 503)
        self.assertEqual(busy["Retry-After"], "1")
        self.assertNotContains(busy, "private detail", status_code=503)
