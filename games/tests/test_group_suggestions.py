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
        self.assertContains(first, 'value="join"', count=6)
        second = self.client.get(self.index, {"page": 2}, HTTP_X_GROUP_OWNER=str(self.user.pk))
        ids = [g.pk for response in (first, second) for g in response.context["games"]]
        self.assertEqual(ids[0], self.game.pk)
        self.assertEqual(len(set(ids)), 19)
        self.assertEqual(len(ids), 19)

    def test_recent_public_activity_breaks_ties_and_join_refreshes_home(self):
        from games.models import CommunityPost
        other = User.objects.create_user(username="writer")
        active = Game.objects.create(title="Zen", genre="Strategy", release_year=2024)
        group = Community.objects.create(game=active, name="Zen", slug="zen")
        for game in (active, self.game):
            Review.objects.create(user=self.user, game=game, rating=9, comment="Good")
        post = CommunityPost.objects.create(community=group, game=active, author=other,
            title="Tips", content="Puzzle", category="tips", moderation_status="approved")
        home = reverse("home")
        page = self.client.get(home)
        self.assertEqual(page.context["social"]["picks"][0], active)
        self.assertContains(page, "1 new discussion in 7 days")
        self.assertEqual(self.client.get(self.index).context["games"][0], active)
        for changes in ({"moderation_status":"pending"}, {"moderation_status":"approved", "removed_at":timezone.now()},
                        {"removed_at":None, "created_at":timezone.now()-timedelta(days=8)}):
            CommunityPost.objects.filter(pk=post.pk).update(**changes)
            page = self.client.get(home)
            self.assertNotContains(page, "1 new discussion in 7 days")
            self.assertEqual(page.context["social"]["picks"][0], self.game)
        self.client.post(reverse("game_group", args=[active.pk]), {"action":"join"})
        self.assertNotIn(active, self.client.get(home).context["social"]["picks"])

    def test_played_steam_game_outweighs_unplayed_and_dropped_is_excluded(self):
        account = SteamAccount.objects.create(user=self.user, steam_id="123")
        for idx, minutes in enumerate((0, 60, 900), 1):
            game = Game.objects.create(title=f"Island {idx}", genre="Adventure", steam_id=idx, release_year=2023)
            SteamOwnedGame.objects.create(steam_account=account, steam_app_id=idx,
                                         playtime_minutes=minutes, name=game.title, game=game)
        page = self.client.get(reverse("home"))
        self.assertEqual([g.title for g in page.context["social"]["picks"]], ["Island 3", "Island 2", "Island 1"])
        LibraryEntry.objects.create(user=self.user, game=game, status="dropped")
        self.assertNotIn(game, self.client.get(reverse("home")).context["social"]["picks"])

    def test_suggestion_limits_hide_replace_and_restore(self):
        for i in range(16):
            Game.objects.create(title=f"Other {i}", genre="Strategy", release_year=2024)
        Review.objects.create(user=self.user, game=self.game, rating=9, comment="Good")
        home = reverse("home")
        url = reverse("suggestion_choice")
        data = {"owner": self.user.pk, "choice": "hide", "game_id": self.game.pk}
        self.assertEqual(len(self.client.get(home).context["social"]["picks"]), 4)
        self.assertContains(self.client.get(self.index), 'value="join"', count=6)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {**data, "owner":0}).status_code, 403)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        picks = self.client.get(home).context["social"]["picks"]
        self.assertEqual(len(picks), 4)
        self.assertNotIn(self.game, picks)
        self.assertContains(self.client.get(self.index, {"q":"Garden"}), "Garden")
        first = self.client.get(self.index, {"scope":"suggested"}).context["games"]
        second = self.client.get(self.index+first.next_url, HTTP_X_GROUP_OWNER=str(self.user.pk)).context["games"]
        self.assertEqual(len(set(first.object_list + second.object_list)), 16)
        self.assertEqual(self.client.get(self.index, {"q":"Garden","scope":"suggested"}).context["games"].paginator.count, 0)
        self.client.post(url, {"owner":self.user.pk, "choice":"restore"})
        self.assertIn(self.game, self.client.get(home).context["social"]["picks"])

    def test_equal_scores_keep_catalog_order_across_home_and_directory(self):
        titles = ["Island " + str(i) for i in range(8)]
        for title in reversed(titles):
            game = Game.objects.create(title=title, genre="Adventure", release_year=2025)
            LibraryEntry.objects.create(user=self.user, game=game, status="playing")
        home = self.client.get(reverse("home")).context["social"]
        directory = self.client.get(self.index, {"scope": "suggested"}).context["games"]
        self.assertEqual([g.title for g in home["picks"]], titles[:4])
        self.assertEqual([g.title for g in directory], titles)
        self.assertEqual(self.client.get(self.index, {"scope": "mine"}).context["games"].paginator.count, 0)
