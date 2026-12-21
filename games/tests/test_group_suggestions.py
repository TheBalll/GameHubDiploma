from datetime import timedelta

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from games.models import (Community, CommunityEvent, CommunityMembership, Game,
                          LibraryEntry, Review, SteamAccount, SteamOwnedGame)


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class GroupSuggestionsTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.user = User.objects.create_user(username="player")
        self.client.force_login(self.user)
        self.index = reverse("game_groups")
        self.game = Game.objects.create(title="Garden", genre="Strategy", release_year=2020)

    def test_library_and_join(self):
        self.assertNotContains(self.client.get(self.index), "gh-pick-label")
        LibraryEntry.objects.create(user=self.user, game=self.game, status="playing")
        self.assertContains(self.client.get(self.index), "In your GameHub library")
        self.assertNotContains(self.client.get(self.index, {"q": "Garden"}), "gh-pick-label")
        url = reverse("game_group", args=[self.game.pk])
        self.assertRedirects(self.client.post(url, {"action": "join"}), url)
        self.assertNotContains(self.client.get(self.index), "gh-pick-label")
        self.assertContains(self.client.get(self.index, {"scope": "mine"}), "Garden")
        Game.objects.create(title="New", genre="Strategy", release_year=2021)
        self.assertContains(self.client.get(self.index), "Matches your interest in Strategy")

    def test_steam_and_negative_review(self):
        self.game.steam_id = 123
        self.game.save()
        account = SteamAccount.objects.create(user=self.user, steam_id="123")
        SteamOwnedGame.objects.create(steam_account=account, steam_app_id=123,
                                     playtime_minutes=180, name="Garden", game=self.game)
        self.assertContains(self.client.get(self.index), "In your Steam library")
        Review.objects.create(user=self.user, game=self.game, rating=2, comment="No")
        self.assertNotContains(self.client.get(self.index), "gh-pick-label")

    def test_events_hidden_and_cancelled(self):
        group = Community.objects.create(game=self.game, slug="garden", name="Garden")
        event = CommunityEvent.objects.create(community=group, game=self.game,
            organizer=self.user, scheduled_at=timezone.now()+timedelta(days=1),
            moderation_status="approved", title="Game night", description="Discuss games",
            category="strategy", age_category="all_ages", supervision="moderated_online")
        self.assertContains(self.client.get(self.index), "1 upcoming activity")
        for field, value in [("event_status", "cancelled"), ("event_status", "scheduled"),
                             ("moderation_status", "pending")]:
            setattr(event, field, value)
            event.save()
            if value != "scheduled":
                self.assertNotContains(self.client.get(self.index), "gh-pick-label")
        CommunityMembership.objects.create(community=group, user=User.objects.create_user("other"))
        self.assertContains(self.client.get(self.index), "1 member")
        group.is_active = False
        group.save()
        self.assertNotContains(self.client.get(self.index), "Garden")

    def test_rating_and_scroll(self):
        for i in range(18):
            Game.objects.create(title=f"Alpha {i}", genre="Strategy", release_year=2024)
        Review.objects.create(user=self.user, game=self.game, rating=9, comment="Good")
        first = self.client.get(self.index)
        self.assertContains(first, "You rated this game 9/10")
        self.assertContains(first, 'value="join"', count=2)
        second = self.client.get(self.index, {"page": 2}, HTTP_X_GROUP_OWNER=str(self.user.pk))
        ids = [g.pk for response in (first, second) for g in response.context["games"]]
        self.assertEqual(ids[0], self.game.pk)
        self.assertEqual(len(set(ids)), 19)
        self.assertEqual(len(ids), 19)
