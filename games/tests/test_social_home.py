from datetime import timedelta

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from games.models import (Community, CommunityEvent, CommunityMembership, CommunityPost,
                          CompatibilityBlock, FriendRequest, Game, RatingPermission, Review, UserProfile)


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class SocialHomeTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.player = User.objects.create_user(username="one")
        self.other = User.objects.create_user(username="two")
        self.client.force_login(self.player)
        self.game = Game.objects.create(title="Garden", release_year=2024, genre="Puzzle")
        self.group = Community.objects.create(game=self.game, name="Garden", slug="garden")
        self.url = reverse("home")

    def test_guest_and_modes(self):
        self.assertContains(self.client.get(self.url), "Find your gaming community")
        with self.settings(GAMEHUB_PRESENTATION=True):
            self.assertNotContains(self.client.get(self.url), 'class="sh"')
        self.assertNotContains(self.client.get(self.url, HTTP_VIA="proxy"), 'class="sh"')
        self.client.logout()
        self.assertNotContains(self.client.get(self.url), 'class="sh"')

    def test_posts_membership_and_visibility(self):
        post = CommunityPost.objects.create(community=self.group, game=self.game, author=self.other,
            title="New tactics", content="Discuss", category="tips", moderation_status="approved")
        self.assertNotContains(self.client.get(self.url), "New tactics")
        CommunityMembership.objects.create(community=self.group, user=self.player)
        result = self.client.get(self.url)
        self.assertContains(result, f"?topic={post.pk}#discussions")
        self.assertIn("no-store", result["Cache-Control"])
        post.moderation_status = "pending"
        post.save()
        self.assertNotContains(self.client.get(self.url), "New tactics")
        post.moderation_status = "approved"
        post.removed_at = timezone.now()
        post.save()
        self.assertNotContains(self.client.get(self.url), "New tactics")

    def test_event(self):
        event = CommunityEvent.objects.create(community=self.group, game=self.game, organizer=self.other,
            title="Tournament", description="Game night", category="strategy", age_category="all_ages",
            supervision="moderated_online", moderation_status="approved",
            scheduled_at=timezone.now()+timedelta(days=1))
        self.assertContains(self.client.get(self.url), f"#activity-{event.pk}")
        page = self.client.get(reverse("game_group", args=[self.game.pk]), {"activity": event.pk})
        self.assertContains(page, "<details open>")
        event.event_status = "cancelled"
        event.save()
        self.assertNotContains(self.client.get(self.url), "Tournament")
        event.event_status = "scheduled"
        event.scheduled_at = timezone.now()-timedelta(hours=1)
        event.save()
        self.assertNotContains(self.client.get(self.url), "Tournament")

    def test_friend_activity(self):
        for user in [self.player, self.other]:
            Review.objects.create(user=user, game=self.game, rating=9, comment="Great")
            UserProfile.objects.update_or_create(user=user, defaults={"compatibility_sharing_mode": "private"})
        self.assertNotContains(self.client.get(self.url), 'class="sh-open"')
        pair = FriendRequest.objects.create(sender=self.other, receiver=self.player, status="accepted")
        result = self.client.get(self.url)
        self.assertContains(result, 'class="sh-open"')
        self.assertNotContains(result, "You both rated")
        UserProfile.objects.filter(user__in=[self.player,self.other]).update(compatibility_sharing_mode="friends")
        self.assertNotContains(self.client.get(self.url), "You both rated")
        RatingPermission.objects.create(friendship=pair, user=self.player)
        self.assertNotContains(self.client.get(self.url), "You both rated")
        grant = RatingPermission.objects.create(friendship=pair, user=self.other)
        self.assertContains(self.client.get(self.url), "You both rated")
        grant.delete()
        self.assertNotContains(self.client.get(self.url), "You both rated")
        CompatibilityBlock.objects.create(blocker=self.other, blocked=self.player)
        self.assertNotContains(self.client.get(self.url), 'class="sh-open"')

    def test_join_from_home(self):
        Review.objects.create(user=self.player, game=self.game, rating=9, comment="Great")
        self.assertContains(self.client.get(self.url), 'aria-label="Join Garden"')
        self.client.post(reverse("game_group", args=[self.game.pk]), {"action":"join"})
        self.assertNotContains(self.client.get(self.url), 'aria-label="Join Garden"')
        self.assertContains(self.client.get(self.url), "Start a discussion in Garden")

    def test_discovery_moves_to_explore_for_signed_in_players(self):
        self.game.background_image = "https://example.org/garden.jpg"
        self.game.save()
        Review.objects.create(user=self.other, game=self.game, rating=9, comment="Great")
        page = self.client.get(self.url)
        self.assertContains(page, 'class="sh"')
        self.assertNotContains(page, '<details class="sh-games"')
        self.assertContains(page, 'data-recommendations ', count=1)
        for marker in ('featured-game-title', 'gh-shortcuts', 'data-mode="preview"',
                       'Explore the Catalog', 'gh-section-picks', 'gh-community-cta', 'upcoming.js'):
            self.assertNotContains(page, marker)
        explore = self.client.get(reverse("games_list"))
        self.assertContains(explore, '<section class="catalog-highlights"')
        self.assertContains(explore, "Featured Game &amp; Community Picks")
        self.assertContains(explore, "9.0/10")
        self.assertEqual(explore.context["featured_game"], self.game)
        self.assertEqual(list(explore.context["community_picks"]), [self.game])
        alternative = Game.objects.create(title="Summit", release_year=2025,
                                          background_image="https://example.org/summit.jpg")
        explore = self.client.get(reverse("games_list"))
        self.assertEqual(explore.context["featured_game"], alternative)
        self.assertEqual(list(explore.context["community_picks"]), [self.game])
        self.client.logout()
        guest = self.client.get(self.url)
        for marker in ('featured-game-title', 'guest-intro', 'data-mode="preview"',
                       'Explore the Catalog', 'gh-section-picks', 'gh-community-cta'):
            self.assertContains(guest, marker)

    def test_feed_actions_share_discussion_state_and_require_membership(self):
        CommunityMembership.objects.create(community=self.group, user=self.player)
        url = reverse("game_group", args=[self.game.pk])
        def send(action, **data):
            return self.client.post(url, dict(action=action, **data),
                                    HTTP_X_DISCUSSION_OWNER=str(self.player.pk))

        self.assertEqual(send("post", category="discussions", title="New strategy",
                              content="How do you solve this puzzle?").status_code, 200)
        post = CommunityPost.objects.get(community=self.group)
        self.assertTrue(send("like", post_id=post.pk).json()["liked"])
        self.assertEqual(send("comment", post_id=post.pk, content="Try the corner tiles.").status_code, 200)
        page = self.client.get(self.url)
        entry = page.context["social"]["posts"][0]
        self.assertEqual((entry.likes, entry.liked, entry.replies), (1, True, 1))
        self.assertContains(page, reverse("public_profile", args=[self.player.pk]))
        self.assertFalse(send("unlike", post_id=post.pk).json()["liked"])
        self.client.force_login(self.other)
        self.assertEqual(send("like", post_id=post.pk).status_code, 403)
        self.assertNotContains(self.client.get(self.url), "New strategy")
        self.assertEqual(self.client.post(url, {"action": "comment", "content": "Hello",
            "post_id": post.pk}, HTTP_X_DISCUSSION_OWNER=str(self.other.pk)).status_code, 403)

    def test_hidden_and_alias_games_do_not_enter_the_feed(self):
        from .test_catalog_identity import confirmed

        self.game.igdb_id = 851
        self.game.save(update_fields=["igdb_id"])
        alias = Game.objects.create(title="Garden Steam", steam_id=511, release_year=2024)
        confirmed(511, 851)
        hidden = Game.objects.create(title="Closed", release_year=2024)
        Community.objects.create(name="Closed", slug="closed", game=hidden, is_active=False)
        FriendRequest.objects.create(sender=self.player, receiver=self.other, status="accepted")
        for game in (self.game, alias, hidden):
            Review.objects.create(user=self.other, game=game, rating=9, comment="Good")
        home = self.client.get(self.url).context["social"]
        self.assertEqual([review.game_id for review in home["friends"]], [self.game.pk])
        CommunityMembership.objects.create(community=self.group, user=self.player)
        mine = self.client.get(reverse("game_groups"), {"scope": "mine", "q": "Steam"})
        self.assertEqual([g.pk for g in mine.context["games"]], [self.game.pk])

    def test_ambiguous_friendships_do_not_expose_comparisons(self):
        for person in (self.player, self.other):
            Review.objects.create(user=person, game=self.game, rating=9, comment="Great")
        for sender, receiver in ((self.player, self.other), (self.other, self.player)):
            pair = FriendRequest.objects.create(sender=sender, receiver=receiver, status="accepted")
            for person in (sender, receiver):
                RatingPermission.objects.create(friendship=pair, user=person)
        self.assertEqual(self.client.get(self.url).context["social"]["friends"], [])
        self.assertNotContains(self.client.get(reverse("my_friends")), "#compare-games")

    def test_shared_shortcut_requires_current_consent(self):
        pair = FriendRequest.objects.create(sender=self.player, receiver=self.other, status="accepted")
        RatingPermission.objects.create(friendship=pair, user=self.player)
        path = reverse("my_friends")
        self.assertNotContains(self.client.get(path), "#compare-games")
        grant = RatingPermission.objects.create(friendship=pair, user=self.other)
        self.assertContains(self.client.get(path), "#compare-games")
        grant.delete()
        self.assertNotContains(self.client.get(path), "#compare-games")

    def test_inactive_accounts_are_not_friend_targets(self):
        self.other.is_active = False
        self.other.save(update_fields=["is_active"])
        profile = reverse("public_profile", args=[self.other.pk])
        self.assertNotContains(self.client.get(reverse("find_friends")), profile)
        self.assertEqual(self.client.get(profile).status_code, 404)
        self.assertEqual(self.client.post(reverse("send_friend_request", args=[self.other.pk])).status_code, 404)
        self.assertFalse(FriendRequest.objects.exists())

    def test_personalized_responses_are_not_cached(self):
        catalog = reverse("games_list")
        for path in (catalog, catalog + "?load_more=1", catalog + "?format=json",
                     reverse("game_detail", args=[self.game.pk]), reverse("friend_requests_page"),
                     reverse("search_results"), reverse("find_friends")):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response["Cache-Control"])
