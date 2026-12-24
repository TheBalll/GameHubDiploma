from datetime import timedelta

from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from games.models import Community, CommunityMembership, CommunityPost, Game, LibraryEntry


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class CommunityPreviewTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.user = User.objects.create_user(username="reader")
        self.client.force_login(self.user)
        self.game = Game.objects.create(title="Winter Lake", release_year=2025)
        self.detail = reverse("game_detail", args=[self.game.pk])
        self.url = reverse("game_group", args=[self.game.pk])
        self.catalog = reverse("games_list")

    def results(self):
        return self.client.get(self.catalog, {"format": "json", "scope": "local"}).json()["games"]

    def test_reads_do_not_create_groups(self):
        self.assertContains(self.client.get(self.catalog), self.url)
        self.assertContains(self.client.get(self.detail), "Be the first to join")
        self.assertEqual(self.results()[0]["group_preview"]["members"], 0)
        self.assertFalse(Community.objects.exists())

    def test_guest_and_inactive_community(self):
        self.assertNotContains(Client(HTTP_HOST="localhost").get(self.detail), self.url)
        Community.objects.create(game=self.game, name="Inactive", slug="inactive", is_active=False)
        self.assertNotIn("group_preview", self.results()[0])
        self.assertNotContains(self.client.get(self.detail), self.url)

    def test_discussion_visibility_and_membership(self):
        row = Community.objects.create(game=self.game, name="Lake", slug="lake")
        CommunityMembership.objects.create(community=row, user=self.user)
        for title in ("Published", "Removed", "Future", "Pending"):
            post = CommunityPost.objects.create(
                community=row, game=self.game, author=self.user, title=title, content="Text",
                category="tips", moderation_status="pending" if title == "Pending" else "approved",
            )
            if title == "Removed":
                CommunityPost.objects.filter(pk=post.pk).update(removed_at=timezone.now())
            if title == "Future":
                CommunityPost.objects.filter(pk=post.pk).update(created_at=timezone.now()+timedelta(days=1))
        info = self.results()[0]["group_preview"]
        self.assertTrue(info["joined"])
        self.assertEqual(info["recent"], 1)
        threads = self.client.get(self.detail).context["group_preview"]["threads"]
        self.assertEqual([t["title"] for t in threads], ["Published"])

    def test_library_access(self):
        LibraryEntry.objects.create(game=self.game, user=self.user, status="playing")
        data = self.client.get(reverse("library_data")).json()
        self.assertEqual(data["games"][0]["community_url"], self.url)

    def test_queries_do_not_increase_per_card(self):
        self.results()
        with CaptureQueriesContext(connection) as single:
            self.results()
        Game.objects.bulk_create([Game(title=f"Lake {i}", release_year=2025) for i in range(11)])
        with CaptureQueriesContext(connection) as batch:
            self.assertEqual(len(self.results()), 12)
        self.assertLessEqual(len(batch), len(single))
