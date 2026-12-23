from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from games.models import Game


class DesktopFlowTests(TestCase):
    def test_guest_start_and_local_preview(self):
        Game.objects.create(release_year=2025, title="Lunar Garden")
        Game.objects.create(release_year=2025, title="Another game")
        home = self.client.get(reverse("home"))
        self.assertContains(home, "Your favorite games.")
        self.assertNotContains(home, "Community feed")
        with patch("games.views.search_igdb_games") as igdb, patch("games.views.search_steam_games") as steam:
            response = self.client.get(reverse("search_results"), {
                "format": "json", "scope": "local", "q": "Lunar",
            })
        self.assertEqual([x["title"] for x in response.json()["games"]], ["Lunar Garden"])
        igdb.assert_not_called()
        steam.assert_not_called()

    def test_profile_sections_and_friend_navigation(self):
        self.client.force_login(User.objects.create_user(username="reader"))
        profile = self.client.get(reverse("profile"))
        for section in ("overview", "recent-activity", "my-games", "my-reviews"):
            self.assertContains(profile, f'href="#{section}"')
            self.assertContains(profile, f'id="{section}"')
        for route in ("my_friends", "find_friends", "friend_requests_page"):
            page = self.client.get(reverse(route))
            self.assertContains(page, f'href="{reverse(route)}" aria-current="page"')
