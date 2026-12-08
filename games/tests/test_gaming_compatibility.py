from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from games.models import Game, IgdbGameMetadata, LibraryEntry, Review, SteamAccount, SteamProduct
from games.services.compatibility_profile import CompatibilityGame, build_compatibility_profiles
from games.services.gaming_compatibility import compare_profiles
from games.services.steam_products import save_steam_product

from .test_catalog_identity import confirmed


def profile(ids, **fields):
    return {("gamehub", pk): CompatibilityGame(saved=True, **fields) for pk in ids}


class CompatibilityMathTests(SimpleTestCase):
    def test_identical_and_disjoint_profiles_preserve_real_zero_and_full_coverage(self):
        first = profile((1, 2, 3), status="completed", rating=9, genres=(7,), themes=(8,), game_modes=(9,))
        self.assertEqual(compare_profiles(first, first).score, 100)
        self.assertEqual(compare_profiles(first, first).coverage, 100)
        second = profile((4, 5, 6), status="completed", genres=(17,), themes=(18,), game_modes=(19,))
        comparison = compare_profiles(first, second)
        self.assertEqual(comparison.score, 0)
        self.assertEqual(comparison.coverage, 90)
        self.assertIsNone(comparison.components["ratings"])
        self.assertEqual(comparison.components["activity"], 0)

    def test_partial_overlap_normalizes_only_available_weights(self):
        first = profile((1, 2, 3), status="playing", genres=(1,))
        second = profile((2, 3, 4, 5), status="playing", genres=(1,))
        second["gamehub", 5].genres = (2,)
        result = compare_profiles(first, second)
        self.assertEqual(result.components["common_games"], 40)
        self.assertAlmostEqual(result.components["activity"], 100 / 3)
        self.assertAlmostEqual(result.components["genres"], 60)
        self.assertEqual(result.shared_interests["genres"], (1,))
        self.assertEqual(result.coverage, 80)
        self.assertAlmostEqual(result.score, 45)
        self.assertEqual(result, compare_profiles(second, first))
        self.assertEqual(result, compare_profiles(dict(reversed(list(first.items()))), second))

    def test_rating_mean_uses_shared_games_and_never_rounds_each_rating(self):
        first = profile((1, 2, 3), rating=10)
        second = profile((1, 2, 3), rating=9)
        second["gamehub", 1].rating = 10
        second["gamehub", 2].rating = 1
        result = compare_profiles(first, second)
        self.assertAlmostEqual(result.components["ratings"], 1700 / 27)
        self.assertEqual(result.coverage, 50)
        self.assertAlmostEqual(result.score, (4000 + 17000 / 27) / 50)
        second["gamehub", 1].rating = None
        result = compare_profiles(first, second)
        self.assertIsNone(result.components["ratings"])
        self.assertIsNone(result.score)
        self.assertEqual(result.coverage, 40)

    def test_missing_metadata_and_negative_interests_do_not_count_as_support(self):
        first = profile((1, 2, 3), status="dropped", rating=1, genres=(7,), themes=(8,))
        second = profile((1, 2, 3), status="plan_to_play", playtime=0)
        result = compare_profiles(first, second)
        self.assertEqual(result.components["common_games"], 100)
        self.assertIsNone(result.components["genres"])
        self.assertIsNone(result.components["activity"])
        self.assertIsNone(result.score)
        self.assertIsNone(compare_profiles(first, {}).components["common_games"])


class CompatibilityProfileTests(TestCase):
    def test_resolves_confirmed_only_deduplicates_and_preserves_known_zero(self):
        first = User.objects.create_user(username="compat-profile-first")
        second = User.objects.create_user(username="compat-profile-second")
        account = SteamAccount.objects.create(user=first, steam_id="123")
        game = Game.objects.create(title="Same title", igdb_id=7001, release_year=2025)
        different = Game.objects.create(title=game.title, release_year=2025)
        confirmed(8001, game.igdb_id)
        LibraryEntry.objects.create(user=first, game=game, status="plan_to_play")
        LibraryEntry.objects.create(user=second, game=different, status="playing")
        Review.objects.create(user=first, game=game, rating=9, comment="Public fixture")
        for app_id, kind in ((8002, "demo"), (8003, "dlc"), (8004, "software"), (8005, "tool")):
            save_steam_product(app_id, kind, SteamProduct.Source.STORE, timezone.now())
            account.owned_games.create(steam_app_id=app_id, name=game.title, playtime_minutes=500)
        account.owned_games.create(steam_app_id=8001, name=game.title, playtime_minutes=0)
        account.owned_games.create(steam_app_id=8009, name=game.title, playtime_minutes=10)
        IgdbGameMetadata.objects.filter(pk=game.igdb_id).update(genres=[0, True, 7, 7, "9"])

        left, right = build_compatibility_profiles(first.pk, second.pk)
        signal, = left.values()
        self.assertEqual(set(left), {("igdb", game.igdb_id)})
        self.assertEqual((signal.saved, signal.owned, signal.playtime, signal.rating, signal.genres), (
            True, True, 0, 9, (7,),
        ))
        self.assertEqual(set(right), {("gamehub", different.pk)})
        self.assertIsNone(right["gamehub", different.pk].playtime)

    def test_unconfirmed_alias_or_conflicting_exact_id_never_matches_the_saved_game(self):
        first = User.objects.create_user(username="compat-catalog-owner")
        second = User.objects.create_user(username="compat-steam-owner")
        account = SteamAccount.objects.create(user=second, steam_id="456")
        game = Game.objects.create(title="Confirmed title", igdb_id=7010, steam_id=8010, release_year=2025)
        confirmed(8011, game.igdb_id)
        LibraryEntry.objects.create(user=first, game=game)
        account.owned_games.create(steam_app_id=8011, name=game.title)
        account.owned_games.create(steam_app_id=8012, name=game.title)
        left, right = build_compatibility_profiles(first.pk, second.pk)
        self.assertEqual(set(left), {("igdb", game.igdb_id)})
        self.assertEqual(set(right), {("steam", 8011)})
        self.assertEqual(compare_profiles(left, right).common_games, ())
