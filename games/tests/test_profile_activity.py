from datetime import timedelta

from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from games.models import Game, LibraryEntry, Review, SteamAccount, SteamOwnedGame
from games.services.profile_activity import ACTIVITY_PAGE_SIZE, recent_activity

from .test_catalog_identity import confirmed


def game(title, **ids):
    return Game.objects.create(title=title, genre="Adventure", release_year=2025, **ids)


class RecentActivityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="owner")
        cls.other = User.objects.create_user(username="other")
        cls.now = timezone.now() - timedelta(minutes=5)

    def test_owner_only_with_no_activity_for_a_different_account(self):
        for user in (AnonymousUser(), User(), User(pk=self.owner.pk, is_active=False)):
            with self.assertRaises(PermissionDenied), self.assertNumQueries(0):
                recent_activity(user)
        title = game("Other game")
        LibraryEntry.objects.create(user=self.other, game=title)
        Review.objects.create(user=self.other, game=title, rating=9)
        SteamAccount.objects.create(user=self.other, steam_id="test-account")
        self.assertEqual(list(recent_activity(self.owner)), [])

    def test_personal_page_fragments_keep_both_page_numbers_and_check_account(self):
        for i in range(16):
            Review.objects.create(user=self.owner, game=game(f"Title {i}"), rating=7)
        self.client.force_login(self.owner)
        for part, marker, excluded in (("reviews", "my-reviews", "recent-activity"),
                                       ("activity", "recent-activity", "my-reviews")):
            url = f"/profile/?fragment={part}&activity_page=2&review_page=2"
            self.assertEqual(self.client.get(url, HTTP_X_GAMEHUB_ACCOUNT=str(self.other.pk)).status_code, 403)
            response = self.client.get(url)
            self.assertContains(response, f'id="{marker}"')
            self.assertNotContains(response, f'id="{excluded}"')
            self.assertContains(response, "Page 2")
            self.assertNotContains(response, "data-statistics")
            self.assertIn("no-store", response["Cache-Control"])

    def test_only_dated_current_records_are_used(self):
        title = game("Voyage")
        entry = LibraryEntry.objects.create(user=self.owner, game=title)
        review = Review.objects.create(user=self.owner, game=title, rating=7)
        LibraryEntry.objects.filter(pk=entry.pk).update(added_at=self.now, status="completed")
        Review.objects.filter(pk=review.pk).update(created_at=self.now + timedelta(minutes=1))
        unknown = LibraryEntry.objects.create(user=self.owner, game=game("Unknown"))
        future = Review.objects.create(user=self.owner, game=game("Future"), rating=7)
        LibraryEntry.objects.filter(pk=unknown.pk).update(added_at=None)
        Review.objects.filter(pk=future.pk).update(created_at=timezone.now() + timedelta(days=1))
        self.assertEqual(list(recent_activity(self.owner)), [
            {"kind": "review", "occurred_at": self.now + timedelta(minutes=1),
             "game_id": title.pk, "title": title.title},
            {"kind": "library", "occurred_at": self.now, "game_id": title.pk, "title": title.title},
        ])
        entry.delete()
        review.delete()
        self.assertFalse(recent_activity(self.owner))

    def test_connection_does_not_expose_steam_id_or_invent_sessions(self):
        account = SteamAccount.objects.create(user=self.owner, steam_id="test-only", last_synced_at=self.now)
        SteamOwnedGame.objects.create(
            steam_account=account, steam_app_id=12, name="Island", playtime_minutes=240, last_played_at=self.now,
        )
        self.assertEqual(list(recent_activity(self.owner)), [{
            "kind": "steam_connected", "occurred_at": account.connected_at, "game_id": None, "title": None,
        }])
        account.delete()
        self.assertFalse(recent_activity(self.owner))

    def test_uses_confirmed_canonical_link_but_not_title_similarity_or_expired_links(self):
        direct = game("Moon", igdb_id=10)
        alias = game("Steam edition", steam_id=11)
        same_title = game("Moon")
        uncertain = game("Old edition", steam_id=12)
        game("Other", igdb_id=13)
        confirmed(11, 10)
        confirmed(12, 13, checked_at=timezone.now() - timedelta(days=90))
        for title in (same_title, uncertain, alias):
            LibraryEntry.objects.create(user=self.owner, game=title)
        events = recent_activity(self.owner)
        self.assertEqual({(row["game_id"], row["title"]) for row in events}, {
            (direct.pk, direct.title), (same_title.pk, same_title.title), (uncertain.pk, uncertain.title),
        })

    def test_equal_dates_across_sources_have_stable_page_boundaries(self):
        games = [game(f"Game {n}") for n in range(ACTIVITY_PAGE_SIZE + 1)]
        for title in games:
            LibraryEntry.objects.create(user=self.owner, game=title)
            Review.objects.create(user=self.owner, game=title, rating=8)
        LibraryEntry.objects.filter(user=self.owner).update(added_at=self.now)
        Review.objects.filter(user=self.owner).update(created_at=self.now)
        first = recent_activity(self.owner, "invalid")
        self.assertEqual((first.number, len(first)), (1, ACTIVITY_PAGE_SIZE))
        self.assertEqual(recent_activity(self.owner, "99999").number, 3)
        items = [row for page in first.paginator.page_range for row in recent_activity(self.owner, page)]
        self.assertEqual([(row["kind"], row["game_id"]) for row in items], [
            (kind, title.pk) for kind in ("library", "review") for title in reversed(games)
        ])

    def test_only_one_batch_of_games_resolved_regardless_of_history_size(self):
        for index in range(ACTIVITY_PAGE_SIZE * 3):
            confirmed(100 + index, 200 + index)
            game(f"Direct {index}", igdb_id=200 + index)
            alias = game(f"Alias {index}", steam_id=100 + index)
            LibraryEntry.objects.create(user=self.owner, game=alias)
            if index == 0:
                with CaptureQueriesContext(connection) as single:
                    self.assertEqual(len(recent_activity(self.owner)), 1)
        with CaptureQueriesContext(connection) as batch:
            page = recent_activity(self.owner, 2)
            self.assertEqual(len(page), ACTIVITY_PAGE_SIZE)
            self.assertTrue(all(row["title"].startswith("Direct") for row in page))
        self.assertEqual(len(single), len(batch))
        self.assertLessEqual(len(batch), 6)
        self.assertTrue(any(f"LIMIT {ACTIVITY_PAGE_SIZE} OFFSET {ACTIVITY_PAGE_SIZE}" in q["sql"] for q in batch))
