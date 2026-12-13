from datetime import timedelta

from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from games.models import (
    Game, IgdbFeatureName, IgdbGameMetadata, LibraryEntry, Review,
    SteamAccount, SteamOwnedGame, SteamProduct,
)
from games.services.profile_statistics import profile_statistics

from .test_catalog_identity import confirmed


class ProfileStatisticsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("player")
        cls.other = User.objects.create_user("another-player")
        cls.account = SteamAccount.objects.create(user=cls.user, steam_id="76561198000001001")

    def game(self, name, genre="Unknown", **ids):
        return Game.objects.create(title=name, genre=genre, release_year=2025, **ids)

    def owned(self, app, name, minutes=None, game=None):
        return SteamOwnedGame.objects.create(
            steam_account=self.account, name=name, steam_app_id=app, playtime_minutes=minutes, game=game,
        )

    def save(self, game, status="playing"):
        return LibraryEntry.objects.create(user=self.user, game=game, status=status)

    def test_collection_sources_status_denominator_and_partial_steam_data(self):
        self.save(self.game("Renamed", steam_id=11), "completed")
        linked = self.game("Linked game")
        self.save(linked, "dropped")
        self.save(self.game("Only here"), "plan_to_play")
        self.save(self.game("Exact: Title!"))
        self.owned(11, "Steam name", 90)
        self.owned(12, "Another title", 0, linked)
        self.owned(13, "exact-title", 15)
        self.owned(14, "No record")
        self.owned(15, "Bonus package", 900)
        SteamProduct.objects.create(steam_app_id=15, product_type="dlc")
        stats = profile_statistics(self.user)
        self.assertEqual((stats["saved"], stats["steam"], stats["total"]), (4, 4, 5))
        self.assertEqual((stats["gamehub_only"], stats["overlap"], stats["steam_only"]), (1, 3, 1))
        self.assertEqual([n for _, n in stats["statuses"]], [1, 1, 1, 1])
        self.assertEqual(stats["completion_rate"], 25)
        self.assertEqual(stats["recorded"], 3)
        self.assertEqual(stats["playtime"], "1 h 45 min")
        self.assertEqual(stats["most_played"], [("Steam name", "1 h 30 min"), ("exact-title", "15 min")])

    def test_aliases_count_once_latest_status_wins_and_conflicting_ids_stay_separate(self):
        first = self.save(self.game("Alias", steam_id=100))
        LibraryEntry.objects.filter(pk=first.pk).update(added_at=None)
        self.save(self.game("Direct", igdb_id=200), "completed")
        confirmed(100, 200)
        self.owned(100, "Different title", 60)
        self.owned(101, "Direct", 1)
        confirmed(101, 201)
        self.save(self.game("Shared", steam_id=102))
        self.owned(103, "Shared", 2)
        stats = profile_statistics(self.user)
        self.assertEqual((stats["total"], stats["saved"], stats["overlap"]), (4, 2, 1))
        self.assertEqual(stats["completion_rate"], 50)
        self.assertEqual(stats["playtime"], "1 h 3 min")

    def test_a_title_cannot_claim_a_game_reserved_by_a_confirmed_alias(self):
        self.save(self.game("Same name", igdb_id=72))
        confirmed(80, 72)
        self.owned(81, "Same name", 7)
        self.owned(80, "Different title", 9)
        stats = profile_statistics(self.user)
        self.assertEqual((stats["total"], stats["overlap"], stats["steam_only"]), (2, 1, 1))
        self.assertEqual(stats["playtime"], "16 min")

    def test_unconfirmed_aliases_do_not_merge_on_guesswork(self):
        self.save(self.game("Catalog", igdb_id=70))
        confirmed(80, 70, checked_at=timezone.now() - timedelta(days=400))
        self.owned(80, "Different", 0)
        self.save(self.game("Same name"))
        self.owned(81, "Same name")
        self.owned(82, "Same name")
        self.assertEqual(profile_statistics(self.user)["total"], 5)

    def test_zero_unknown_disconnected_and_empty_collection(self):
        stats = profile_statistics(self.other)
        self.assertFalse(stats["connected"])
        self.assertEqual(stats["total"], 0)
        self.assertIsNone(stats["average"])
        self.assertIsNone(stats["completion_rate"])
        self.owned(15, "Missing")
        self.assertIsNone(profile_statistics(self.user)["playtime"])
        self.owned(16, "Recorded", 0)
        stats = profile_statistics(self.user)
        self.assertEqual(stats["playtime"], "0 min")
        self.assertEqual(stats["most_played"], [])
        self.assertIsNone(stats["completion_rate"])
        with self.assertRaises(PermissionDenied):
            profile_statistics(AnonymousUser())

    def test_distribution_and_repeated_genres_from_ratings_not_ownership(self):
        IgdbGameMetadata.objects.create(igdb_id=15, genres=[5, 5])
        IgdbFeatureName.objects.create(kind="genres", igdb_id=5, name="Adventure", observed_at=timezone.now())
        for game, score in [
            (self.game("First", igdb_id=15), 10),
            (self.game("Second", "Adventure, Adventure, Steam Game"), 8),
            (self.game("Third", "Adventure"), 3),
            (self.game("Fourth", "Unknown"), 3),
        ]:
            Review.objects.create(user=self.user, game=game, rating=score)
        self.save(self.game("Unrated", "Adventure"))
        Review.objects.create(user=self.other, game=game, rating=10)
        stats = profile_statistics(self.user)
        self.assertEqual((stats["reviews"], stats["average"]), (4, 6))
        self.assertEqual([n for _, n in stats["distribution"]], [0, 0, 2, 0, 0, 0, 0, 1, 0, 1])
        self.assertEqual(stats["genres"], [("Adventure", 2)])

    def test_statistics_and_activity_are_owner_only_and_not_cached(self):
        url = reverse("profile")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self.client.get(url, {"fragment": "statistics"}).status_code, 302)
        self.owned(1, "Private <script>game</script>", 150)
        own = self.game("Activity <em>title</em>")
        self.save(own)
        self.client.force_login(self.user)
        response = self.client.get(url, {"user_id": self.other.pk})
        self.assertIn("no-store", response["Cache-Control"])
        self.assertContains(response, "Private &lt;script&gt;game&lt;/script&gt;")
        self.assertContains(response, "Activity &lt;em&gt;title&lt;/em&gt;")
        self.assertContains(response, "Connected Steam")
        self.assertNotContains(response, self.account.steam_id)
        fragment = self.client.get(url, {"fragment": "statistics"})
        self.assertIn("no-store", fragment["Cache-Control"])
        self.assertContains(fragment, "Recorded Steam playtime")
        self.assertNotContains(fragment, "Recent activity")
        self.client.force_login(self.other)
        swapped = self.client.get(url, {"fragment": "statistics"}, HTTP_X_GAMEHUB_ACCOUNT=str(self.user.pk))
        self.assertEqual(swapped.status_code, 403)
        self.assertNotContains(self.client.get(url, {"user_id": self.user.pk}), "Private &lt;script&gt;")
        public = self.client.get(reverse("public_profile", args=[self.user.pk]))
        for marker in ("data-profile-insights", "Private &lt;script&gt;", "Recent activity", "Recorded Steam playtime"):
            self.assertNotContains(public, marker)

    def test_history_and_review_pages_are_bounded_and_independent(self):
        self.client.force_login(self.user)
        for i in range(12):
            game = self.game(f"Game {i}")
            self.save(game)
            Review.objects.create(user=self.user, game=game, rating=9)
        response = self.client.get(reverse("profile"), {"activity_page": 2, "review_page": 2})
        self.assertEqual(len(response.context["library_entries"]), 5)
        for key in ("activity", "user_reviews"):
            self.assertEqual((response.context[key].number, len(response.context[key])), (2, 5))
        self.assertContains(response, "activity_page=3&amp;review_page=2#recent-activity")
        self.assertContains(response, "review_page=3&amp;activity_page=2#my-reviews")
        self.assertEqual(self.client.get(reverse("profile"), {"activity_page": "n/a"}).status_code, 200)

    def test_query_count_is_constant_for_larger_collections(self):
        def measure(apps):
            for app in apps:
                game = self.game(f"Title {app}", "Adventure", steam_id=app)
                self.save(game)
                self.owned(app, game.title, 60, game)
                Review.objects.create(user=self.user, game=game, rating=9)
                confirmed(app, app + 100)
            with CaptureQueriesContext(connection) as queries:
                stats = profile_statistics(self.user)
            self.assertEqual(stats["overlap"], stats["total"])
            expected = [("Adventure", stats["total"])] if stats["total"] >= 2 else []
            self.assertEqual(stats["genres"], expected)
            return len(queries)
        small = measure([1000])
        self.assertEqual(measure([1001]), small)
        self.assertEqual(measure(range(1002, 1062)), small)
