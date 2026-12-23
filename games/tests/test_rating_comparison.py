from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from games.models import CompatibilityBlock, FriendRequest, Game, RatingPermission, Review


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class RatingComparisonTests(TestCase):
    def setUp(self):
        self.a, self.b = [User.objects.create_user(username=name) for name in ("Kai", "Sam")]
        self.link = FriendRequest.objects.create(sender=self.a, receiver=self.b, status="accepted")
        self.clients = {}
        for person in (self.a, self.b):
            self.clients[person] = Client(HTTP_HOST="localhost")
            self.clients[person].force_login(person)
        self.game = Game.objects.create(title="Summit", release_year=2025)
        for person in self.clients:
            Review.objects.create(user=person, game=self.game, rating=8, comment="Good")
        self.profile = reverse("public_profile", args=[self.b.pk])
        self.url = reverse("rating_permission", args=[self.b.pk])

    def choose(self, person, choice="allow", **headers):
        friend = self.a if person == self.b else self.b
        return self.clients[person].post(reverse("rating_permission", args=[friend.pk]),
            {"owner":person.pk, "friendship":self.link.pk, "choice":choice}, **headers)

    def test_mutual_then_withdraw(self):
        client = self.clients[self.a]
        self.assertContains(client.get(self.profile), "Allow comparison")
        for _ in range(2):
            self.assertEqual(self.choose(self.a).status_code, 302)
        self.assertEqual(RatingPermission.objects.count(), 1)
        self.assertNotContains(client.get(self.profile), 'class="compare-game"')
        self.assertNotContains(client.get(reverse("home")), "You both rated")
        self.choose(self.b)
        page = client.get(self.profile)
        self.assertIn("no-store", page["Cache-Control"])
        self.assertContains(page, 'class="compare-game"', count=1)
        self.assertContains(page, reverse("game_group", args=[self.game.pk]))
        self.assertContains(client.get(reverse("home")), "You both rated")
        self.choose(self.b, "withdraw")
        self.assertNotContains(client.get(self.profile), 'class="compare-game"')
        self.assertNotContains(client.get(reverse("home")), "You both rated")

    def test_threshold_block_and_removal(self):
        self.choose(self.a)
        self.choose(self.b)
        Review.objects.filter(user=self.a).update(rating=6)
        self.assertContains(self.clients[self.a].get(self.profile), "No shared favorites")
        CompatibilityBlock.objects.create(blocker=self.b, blocked=self.a)
        self.assertNotContains(self.clients[self.a].get(self.profile), 'id="compare-games"')
        self.assertEqual(self.choose(self.a).status_code, 404)
        self.link.delete()
        self.assertFalse(RatingPermission.objects.exists())

    def test_invalid_requests(self):
        client = self.clients[self.a]
        self.assertEqual(client.get(self.url).status_code, 405)
        self.assertEqual(self.choose(self.a, "unknown").status_code, 404)
        self.assertEqual(self.choose(self.a, HTTP_VIA="proxy").status_code, 404)
        with self.settings(GAMEHUB_PRESENTATION=True):
            self.assertEqual(self.choose(self.a).status_code, 404)
        csrf = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        csrf.force_login(self.a)
        self.assertEqual(csrf.post(self.url).status_code, 403)
        self.assertEqual(client.post(self.url, {"owner":self.b.pk, "choice":"allow"}).status_code, 403)
        self.link.status = "pending"
        self.link.save()
        self.assertEqual(self.choose(self.a).status_code, 404)
        self.assertFalse(RatingPermission.objects.exists())

    def test_removing_user_clears_both_permissions_but_keeps_other_pairs(self):
        third = User.objects.create_user(username="third")
        other = FriendRequest.objects.create(sender=self.b, receiver=third, status="accepted")
        keep = RatingPermission.objects.create(friendship=other, user=self.b)
        for person in (self.a, self.b):
            RatingPermission.objects.create(friendship=self.link, user=person)
        self.a.delete()
        self.assertEqual(list(RatingPermission.objects.all()), [keep])
        other.delete()
        self.assertFalse(RatingPermission.objects.exists())

    def test_privacy_lists_only_outgoing_and_withdraws_own_permission(self):
        client = self.clients[self.a]
        path = reverse("privacy_settings")
        self.choose(self.b)
        self.assertNotContains(client.get(path), "Withdraw permission")
        self.choose(self.a)
        self.assertContains(client.get(reverse("account_settings")), path)
        self.assertContains(client.get(path), "@Sam")
        self.assertContains(client.get(path), "View shared favorites")
        self.choose(self.b, "withdraw")
        self.assertContains(client.get(path), "Waiting for mutual consent")
        self.assertNotContains(client.get(path), "View shared favorites")
        self.choose(self.b)
        data = {"friendship": self.link.pk, "origin": "privacy", "choice": "withdraw", "owner": self.b.pk}
        self.assertEqual(client.post(self.url, data).status_code, 403)
        data["owner"] = self.a.pk
        self.assertRedirects(client.post(self.url, data), path)
        self.assertNotContains(client.get(path), "Withdraw permission")
        self.assertTrue(RatingPermission.objects.filter(user=self.b).exists())

    def test_privacy_excludes_blocks_and_guests(self):
        self.choose(self.a)
        CompatibilityBlock.objects.create(blocker=self.b, blocked=self.a)
        path = reverse("privacy_settings")
        self.assertNotContains(self.clients[self.a].get(path), "@Sam")
        self.assertEqual(Client(HTTP_HOST="localhost").get(path).status_code, 302)
