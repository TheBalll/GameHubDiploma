"""Compare fixed synthetic histories against independently chosen ranking expectations."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from games.models import Game, IgdbGameMetadata, LibraryEntry, Review, SteamAccount, SteamIgdbIdentity, SteamOwnedGame
from games.services.recommendation_ranking import rank_local_recommendations, rank_recommendations


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}})
class RecommendationCalibrationTests(TestCase):
    def game(self, number, **features):
        if features:
            IgdbGameMetadata.objects.create(igdb_id=number, **features)
        return Game.objects.create(igdb_id=number, title=f"Game {number}", release_year=2020, developer="Studio")

    def test_same_candidates_across_focused_and_varied_histories(self):
        # Two equally liked games per interest. All other saved games are neutral.
        history = [
            self.game(100 + index, genres=[11 + group], themes=[21 + group], game_modes=[31 + group])
            for index, group in enumerate((0, 0, 1, 1, 2, 2))
        ]
        self.game(201, genres=[11], themes=[21], game_modes=[31])
        self.game(202, genres=[11], themes=[21])
        self.game(203, genres=[11], game_modes=[31])
        self.game(204, themes=[21], game_modes=[31])
        self.game(205)  # No metadata and no catalog labels.
        # Expected percentages calculated by hand, without importing scoring constants.
        for groups, expected in ((1, [90, 73, 67, 40]), (2, [45, 36, 34, 20]), (3, [30, 24, 22, 13])):
            with self.subTest(groups=groups):
                user = User.objects.create_user(username=f"profile-{groups}")
                for index, game in enumerate(history):
                    status = "completed" if index < groups * 2 else "plan_to_play"
                    LibraryEntry.objects.create(user=user, game=game, status=status)
                items = rank_local_recommendations(user).items
                self.assertEqual([item.igdb_id for item in items], [201, 202, 203, 204])
                self.assertEqual([item.match_score for item in items], expected)

    def test_ratings_outweigh_conflicting_completion_and_long_playtime(self):
        user = User.objects.create_user(username="critical")
        account = SteamAccount.objects.create(user=user, steam_id="123")
        for number in (101, 102, 103, 104):
            liked = number < 103
            game = self.game(number, genres=[11 if liked else 12], themes=[21 if liked else 22])
            Review.objects.create(user=user, game=game, rating=7 if liked else 4, comment="Review")
            LibraryEntry.objects.create(user=user, game=game, status="dropped" if liked else "completed")
            if not liked:
                SteamOwnedGame.objects.create(
                    steam_account=account, steam_app_id=number, game=game, name=game.title, playtime_minutes=6000,
                )
        self.game(201, genres=[12], themes=[22], total_rating=99, total_rating_count=500)
        self.game(202, genres=[11], themes=[21], total_rating=10, total_rating_count=500)
        self.game(203, genres=[11], themes=[22])
        items = rank_local_recommendations(user).items
        self.assertEqual([(i.igdb_id, i.match_score) for i in items], [(202, 73), (203, None)])

    def test_steam_confidence_counts_distinct_games_and_checks_two_hours(self):
        user = User.objects.create_user(username="steam")
        account = SteamAccount.objects.create(user=user, steam_id="123")
        for number in (101, 102, 103):
            self.game(number, genres=[11], themes=[21])
        self.game(201, genres=[11], themes=[21])
        # Two AppIDs refer to the first game. They cannot act as two independent sources.
        for app, number, minutes in ((301, 101, 600), (302, 101, 300), (303, 102, 120), (304, 103, 119)):
            SteamIgdbIdentity.objects.create(
                steam_app_id=app, metadata_id=number, status=SteamIgdbIdentity.Status.MATCHED,
                last_checked=timezone.now(),
            )
            SteamOwnedGame.objects.create(
                steam_account=account, steam_app_id=app, name="Steam title", playtime_minutes=minutes,
            )
        before = rank_local_recommendations(user)
        self.assertEqual(before.mode, "personalized")
        self.assertEqual([(i.igdb_id, i.match_score) for i in before.items], [(201, None)])
        SteamOwnedGame.objects.filter(steam_account=account, steam_app_id=304).update(playtime_minutes=120)
        after = rank_local_recommendations(user)
        self.assertEqual([(i.igdb_id, i.match_score) for i in after.items], [(201, 73)])

    def test_neutral_review_does_not_replace_missing_evidence(self):
        user = User.objects.create_user(username="sparse")
        for number, rating in ((101, 10), (102, 6)):
            game = self.game(number, genres=[11], themes=[21])
            Review.objects.create(user=user, game=game, rating=rating, comment="Review")
        self.game(201, genres=[11], themes=[21])
        self.game(202, total_rating=90, total_rating_count=200)
        sparse = rank_local_recommendations(user)
        self.assertEqual(sparse.mode, "general")
        self.assertEqual([(i.igdb_id, i.match_score) for i in sparse.items], [(202, None), (201, None)])
        Review.objects.filter(user=user, game__igdb_id=102).update(rating=7)
        personal = rank_local_recommendations(user)
        self.assertEqual(personal.mode, "personalized")
        self.assertEqual([(i.igdb_id, i.match_score) for i in personal.items], [(201, 73)])

    @patch("games.services.igdb_recommendation_candidates.query_igdb")
    def test_reversing_library_interests_reverses_local_and_external_ranking(self, igdb):
        history = [self.game(100 + i, genres=[genre], themes=[21]) for i, genre in enumerate((11, 11, 12, 12))]
        self.game(201, genres=[11], themes=[21])
        for genre, order in ((11, [201, 202]), (12, [202, 201])):
            with self.subTest(favorite=genre):
                user = User.objects.create_user(username=f"fan-{genre}")
                for index, game in enumerate(history):
                    completed = (index < 2) == (genre == 11)
                    LibraryEntry.objects.create(user=user, game=game, status="completed" if completed else "playing")
                igdb.side_effect = [
                    [{"id": 201}, {"id": 202}],
                    [{"id": 202, "name": "External", "genres": [12], "themes": [21]}],
                ]
                items = rank_recommendations(user).items
                self.assertEqual([i.igdb_id for i in items], order)
                self.assertEqual([i.match_score for i in items], [53, 43])
                self.assertEqual({i.source for i in items}, {"local", "external"})
                self.assertFalse(Game.objects.filter(igdb_id=202).exists())

    @patch("games.services.igdb_recommendation_candidates.query_igdb")
    def test_diversity_can_promote_a_close_contender_but_not_a_weaker_one(self, igdb):
        user = User.objects.create_user(username="series")
        features = {"genres": [11], "themes": [21], "game_modes": [31]}
        for index in range(6):
            tags = [41] + ([42] if index < 3 else []) + ([43] if index < 2 else [])
            game = self.game(100 + index, **features, keywords=tags)
            Review.objects.create(user=user, game=game, rating=10, comment="Review")
        cards = [
            {"id": number, "name": title, "franchises": [series], "keywords": [tag], **features}
            for number, title, series, tag in (
                (201, "A", 1, 41), (202, "B", 1, 41), (203, "C", 2, 42), (204, "D", 3, 43),
            )
        ]
        igdb.side_effect = [[{"id": card["id"]} for card in cards], cards]
        items = rank_recommendations(user).items
        self.assertEqual([(i.title, i.match_score) for i in items], [("A", 100), ("C", 95), ("B", 100), ("D", 93)])
