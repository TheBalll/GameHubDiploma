from unittest.mock import patch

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

    def test_community_empty_states_preserve_the_search(self):
        empty = self.client.get(self.index, {"scope": "mine"})
        self.assertContains(empty, "Join your first community")
        self.assertNotContains(empty, "group-search")
        search = {"scope": "mine", "q": "A & B"}
        result = self.client.get(self.index, search)
        self.assertContains(result, "Clear search")
        self.assertContains(result, self.index + "?q=A%20%26%20B")
        self.assertContains(self.client.get(self.index, {"q": search["q"]}),
                            reverse("games_list") + "?q=A%20%26%20B")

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
        self.assertEqual(post.moderation_status, "approved")
        self.client.force_login(User.objects.create_user(username="reader"))
        self.assertContains(self.client.get(self.path), "One topic")
        self.assertContains(self.client.get(self.index), "1 member · 1 discussion")
        # Existing pending posts retain their review workflow.
        post.moderation_status = "pending"
        post.save()
        decision = {"action":"approve", "post_id":post.pk, "revision":post.updated_at.isoformat()}
        self.client.force_login(User.objects.create_user(username="other"))
        self.assertNotContains(self.client.get(self.path), "One topic")
        self.assertContains(self.client.get(self.index), "1 member · 0 discussions")
        self.assertEqual(self.client.post(self.path, decision).status_code, 403)
        self.client.force_login(User.objects.create_superuser(username="reviewer"))
        self.assertContains(self.client.get(self.path), "Approve")
        self.assertRedirects(self.client.post(self.path, decision), self.path)
        self.assertEqual(self.client.post(self.path, decision).status_code, 404)
        post.refresh_from_db()
        self.assertEqual(post.moderation_status, "approved")
        self.assertContains(self.client.get(self.index), "1 member · 1 discussion")
        self.assertEqual(self.client.get(self.path).context["selected"].activity["recent"], 1)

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

    def external_link(self):
        data = {"id": 900, "name": "External Garden"}
        with patch("games.views.search_igdb_games", return_value=[data]), patch("games.views.search_steam_games", return_value=[]):
            results = self.client.get(reverse("search_results"), {"q": data["name"], "format": "json"})
        return results.json()["games"][0]["community_url"]

    def test_external_membership(self):
        from games.models import LibraryEntry

        url = self.external_link()
        with patch("games.game_group_views.get_game_by_id", return_value={"id": 900, "name": "External Garden"}) as fetch:
            self.assertContains(self.client.get(url), "Join Community")
            fetch.assert_not_called()
            self.assertEqual(Game.objects.count(), 1)
            for _ in range(2):
                response = self.client.post(url, {"action": "join"})
                game = Game.objects.get(igdb_id=900)
                self.assertRedirects(response, reverse("game_group", args=[game.pk]))
            fetch.assert_called_once_with(900)
        self.assertEqual(CommunityMembership.objects.get().community.game, game)
        self.assertFalse(LibraryEntry.objects.exists())

    def test_external_identity_and_access(self):
        url = self.external_link()
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        strict.force_login(self.owner)
        self.assertEqual(strict.post(url, {"action": "join"}).status_code, 403)
        with patch("games.game_group_views.get_game_by_id") as fetch:
            for data, status in [({"id": 899}, 503), ({"id": 900, "game_type": {"type": "DLC"}}, 404)]:
                fetch.return_value = data
                self.assertEqual(self.client.post(url, {"action": "join"}).status_code, status)
            self.client.force_login(User.objects.create_user(username="other"))
            self.assertEqual(self.client.post(url, {"action": "join"}).status_code, 403)
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual(Game.objects.count(), 1)
        self.assertFalse(CommunityMembership.objects.exists())

    def test_external_failed_join_rolls_back_import(self):
        from games.services.community_actions import StaleSubmission

        url = self.external_link()
        with patch("games.game_group_views.get_game_by_id", return_value={"id": 900, "name": "External Garden"}), \
                patch("games.game_group_views.change", side_effect=StaleSubmission("changed")):
            self.assertEqual(self.client.post(url, {"action": "join"}).status_code, 409)
        self.assertFalse(Game.objects.filter(igdb_id=900).exists())
        self.assertFalse(Community.objects.exists())

    def steam_link(self):
        data = {"id": 902, "title": "Steam Garden"}
        with patch("games.views.search_igdb_games", return_value=[]), patch("games.views.search_steam_games", return_value=[data]):
            results = self.client.get(reverse("search_results"), {"q": data["title"], "format": "json"})
        return results.json()["games"][0]["community_url"]

    def test_steam_only_join(self):
        from games.models import LibraryEntry
        url = self.steam_link()
        with patch("games.game_group_views.get_steam_game_by_id", return_value={
            "steam_appid": 902, "name": "Steam Garden", "type": "game",
        }) as fetch:
            self.assertContains(self.client.get(url), "Join Community")
            self.assertFalse(Game.objects.filter(steam_id=902).exists())
            for _ in range(2):
                response = self.client.post(url, {"action": "join"})
                game = Game.objects.get(steam_id=902)
                self.assertRedirects(response, reverse("game_group", args=[game.pk]))
            fetch.assert_called_once_with(902)
        self.assertEqual(CommunityMembership.objects.get().community.game, game)
        self.assertFalse(LibraryEntry.objects.exists())

    def test_steam_library_confirmed_alias(self):
        from games.models import SteamAccount, SteamOwnedGame
        from games.tests.test_catalog_identity import confirmed
        confirmed(902, 990)
        self.game.igdb_id = 990
        self.game.save()
        self.client.post(self.path, {"action": "join"})
        account = SteamAccount.objects.create(user=self.owner, steam_id="123")
        SteamOwnedGame.objects.create(steam_account=account, steam_app_id=902, name="Steam Garden")
        combined = self.client.get(reverse("library_data")).json()["games"][0]
        self.assertEqual(combined["steam_name"], "Steam Garden")
        self.assertRedirects(self.client.get(combined["community_url"]), self.path)
        response = self.client.get(reverse("steam_library"))
        url = response.context["page_games"][0]["community_url"]
        self.assertContains(response, url)
        self.assertRedirects(self.client.get(url), self.path)
        self.assertRedirects(self.client.post(url, {"action": "join"}), self.path)
        self.assertEqual(Community.objects.count(), 1)
        self.assertEqual(Game.objects.count(), 1)

    def test_invalid_steam_product_and_ticket(self):
        url = self.steam_link()
        with patch("games.game_group_views.get_steam_game_by_id") as fetch:
            forged = url.replace("/steam/", "/igdb/")
            self.assertEqual(self.client.post(forged, {"action": "join"}).status_code, 403)
            for kind in ("demo", "dlc", "software", None):
                fetch.return_value = {"steam_appid": 902, "name": "Steam Garden", "type": kind}
                self.assertEqual(self.client.post(url, {"action": "join"}).status_code, 404)
            fetch.return_value = {"steam_appid": 903, "type": "game", "name": "Other"}
            self.assertEqual(self.client.post(url, {"action": "join"}).status_code, 503)
        self.assertEqual(Game.objects.count(), 1)
        self.assertFalse(Community.objects.exists())

    def test_stale_steam_match_cannot_split_community(self):
        from datetime import timedelta
        from django.utils import timezone
        from games.tests.test_catalog_identity import confirmed
        url = self.steam_link()
        confirmed(902, 990, checked_at=timezone.now() - timedelta(days=365))
        self.game.igdb_id = 990
        self.game.save()
        self.assertEqual(self.client.post(url, {"action": "join"}).status_code, 409)
        self.assertEqual(Game.objects.count(), 1)
        self.assertFalse(Community.objects.exists())

    def test_banner_uses_verified_steam_alias_without_changing_game(self):
        from games.tests.test_catalog_identity import confirmed
        self.game.igdb_id = 990
        self.game.save()
        confirmed(902, 990)
        self.assertContains(self.client.get(self.path), "/steam/apps/902/header.jpg")
        self.game.refresh_from_db()
        self.assertIsNone(self.game.steam_id)

    @override_settings(IGDB_CLIENT_ID="fixture", IGDB_CLIENT_SECRET="fixture")
    @patch("games.game_group_views.query_igdb")
    def test_artwork_is_cached_and_does_not_import(self, provider):
        from django.core.cache import cache
        cache.delete_many(["groups:art:v1:991", "groups:art:v1:991:lock"])
        self.game.igdb_id = 991
        self.game.save()
        provider.return_value = [{"id": 991, "external_games": [
            {"external_game_source": {"name": "Steam"}, "uid": "901"}], "artworks": [{"image_id":"abc"}]}]
        url = reverse("group_art", args=[self.game.pk])
        for _ in range(2):
            self.assertEqual(self.client.get(url).json(), {"steam":901, "art":"abc"})
        self.assertEqual(provider.call_count, 1)
        self.game.refresh_from_db()
        self.assertIsNone(self.game.steam_id)

    def test_steam_header_is_not_primary_card_poster(self):
        self.game.steam_id = 123
        self.game.background_image = "https://example.org/header.jpg"
        self.game.save()
        self.assertContains(self.client.get(self.index), "123/library_600x900.jpg")
        self.assertContains(self.client.get(self.path), "123/header.jpg")
