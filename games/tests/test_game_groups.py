from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from games.models import Game, Community, CommunityMembership, CommunityPost


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class LocalGroupTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.owner = User.objects.create_user(username="owner")
        self.client.force_login(self.owner)
        self.game = Game.objects.create(title="Example", release_year=2025)
        self.path = reverse("game_group", args=[self.game.pk])
        self.index = reverse("game_groups")

    def test_local_membership(self):
        Community.objects.create(name="City Gaming", city_theme="City", slug="city", country_code="BG")
        self.assertNotContains(self.client.get(self.index), "City Gaming")
        self.assertContains(self.client.get(self.path), reverse("game_detail", args=[self.game.pk]))
        self.assertEqual(Community.objects.count(), 1)
        for _ in range(2):
            self.assertRedirects(self.client.post(self.path, {"action":"join"}), self.path)
        self.assertEqual(CommunityMembership.objects.count(), 1)
        self.client.logout()
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.index, {"scope":"mine"}), "Example")
        self.client.post(self.path, {"action":"leave"})
        self.assertFalse(CommunityMembership.objects.exists())

    def test_moderation(self):
        self.client.post(self.path, {"action":"join"})
        self.client.post(self.path, {"action":"post", "title":"One topic", "category":"tips", "content":"A tip"})
        post = CommunityPost.objects.get()
        self.assertEqual(post.game_id, self.game.pk)
        decision = {"action":"approve", "post_id":post.pk, "revision":post.updated_at.isoformat()}
        self.client.force_login(User.objects.create_user(username="other"))
        self.assertNotContains(self.client.get(self.path), "One topic")
        self.assertEqual(self.client.post(self.path, decision).status_code, 403)
        self.client.force_login(User.objects.create_superuser(username="reviewer"))
        self.assertContains(self.client.get(self.path), "Approve")
        self.assertRedirects(self.client.post(self.path, decision), self.path)
        self.assertEqual(self.client.post(self.path, decision).status_code, 404)
        post.refresh_from_db()
        self.assertEqual(post.moderation_status, "approved")

    def test_guard(self):
        self.assertEqual(self.client.get(self.path, HTTP_VIA="proxy").status_code, 404)
        with override_settings(GAMEHUB_PRESENTATION=True):
            self.assertEqual(self.client.get(self.path).status_code, 404)
        c = Client(enforce_csrf_checks=True, HTTP_HOST="localhost")
        c.force_login(self.owner)
        self.assertEqual(c.post(self.path, {"action":"join"}).status_code, 403)

    def test_scrolling_filtered_memberships(self):
        for i in range(14):
            game = Game.objects.create(title=f"Sample {i:02}", release_year=2025)
            if i < 13:
                group = Community.objects.create(name=game.title, slug=f"g-{i}", game=game)
                CommunityMembership.objects.create(community=group, user=self.owner)
        query = {"scope": "mine", "q": "Sample"}
        first = self.client.get(self.index, query)
        self.assertContains(first, 'data-game="', count=12)
        self.assertContains(first, "scope=mine&amp;q=Sample&amp;page=2")
        query["page"] = 2
        last = self.client.get(self.index, query, HTTP_X_GROUP_OWNER=str(self.owner.pk))
        self.assertContains(last, 'data-game="', count=1)
        self.assertContains(last, "Sample 12")
        self.assertNotContains(last, "Sample 13")
        self.assertNotContains(last, "<html")
        self.assertContains(last, 'data-next=""')
        self.assertEqual(self.client.get(self.index, query, HTTP_X_GROUP_OWNER="wrong").status_code, 403)
