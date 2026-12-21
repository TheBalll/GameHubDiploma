from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from games.models import Game, LibraryEntry, Review


class PlayerPageTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="writer")
        self.url = reverse("public_profile", args=[self.owner.pk])
        self.client.force_login(self.owner)

    def test_empty_and_actions(self):
        page = self.client.get(self.url)
        self.assertContains(page, "No games in this library yet.")
        self.assertContains(page, "No reviews written yet.")
        self.assertContains(page, "Edit Profile")
        self.client.force_login(User.objects.create_user(username="reader"))
        self.assertContains(self.client.get(self.url), "Add Friend")

    def test_independent_pages(self):
        for i in range(25):
            game = Game.objects.create(title=f"Game {i}", release_year=2025)
            LibraryEntry.objects.create(user=self.owner, game=game)
            if i < 7:
                Review.objects.create(user=self.owner, game=game, rating=9, comment="Great")
        page = self.client.get(self.url)
        self.assertContains(page, 'class="player-game"', count=5)
        self.assertContains(page, 'class="player-review"', count=3)
        self.assertEqual(page.context["games_count"], 25)
        self.assertEqual(page.context["reviews_count"], 7)
        self.assertContains(page, "Game 24")
        second = self.client.get(self.url, {"games":2, "reviews":2})
        self.assertContains(second, "?games=3&amp;reviews=2")
        self.assertContains(second, "?reviews=3&amp;games=2")
        self.assertNotContains(second, "Game 24")
        last = self.client.get(self.url, {"games":5, "reviews":3})
        self.assertContains(last, 'class="player-review"', count=1)
        self.assertContains(last, "Game 0")
        self.assertEqual(self.client.get(self.url, {"games":"x","reviews":"999"}).status_code, 200)
