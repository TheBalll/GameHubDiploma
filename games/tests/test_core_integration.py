from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.test import Client, TestCase
from django.urls import reverse

from games.models import FriendRequest, Game, LibraryEntry, Review, UserProfile
from games.services.preference_profile import build_user_preference_profile

from .test_catalog_identity import confirmed


AJAX = {"X-Requested-With": "XMLHttpRequest"}


class AccountIntegrationTests(TestCase):
    def test_registration_profile_update_public_view_and_session_lifecycle(self):
        client = Client(enforce_csrf_checks=True)
        password = "Temporary-integration-password-42!"
        login = {"username": "profile-integration", "password": password}
        profile_url = reverse("profile")
        login_url = reverse("login")

        def submit(name, data=None):
            return client.post(reverse(name), {
                **(data or {}), "csrfmiddlewaretoken": client.cookies[settings.CSRF_COOKIE_NAME].value,
            })

        client.get(reverse("register"))
        self.assertRedirects(submit("register", {
            "username": login["username"], "password1": password, "password2": password,
        }), login_url, fetch_redirect_response=False)
        user = User.objects.get(username=login["username"])
        user.email = "private-profile@example.test"
        user.save(update_fields=["email"])

        self.assertRedirects(submit("login", login), reverse("home"), fetch_redirect_response=False)
        self.assertEqual(client.get(profile_url).status_code, 200)
        profile = UserProfile.objects.get(user=user)
        self.assertRedirects(submit("edit_profile", {
            "username": user.username, "profile_name": "Integration Player", "bio": "Public profile bio",
        }), profile_url)
        profile.refresh_from_db()
        self.assertEqual((profile.profile_name, profile.bio), ("Integration Player", "Public profile bio"))

        other_user = User.objects.create_user(username="public-profile-viewer")
        other = Client()
        other.force_login(other_user)
        public = other.get(reverse("public_profile", args=[user.pk]))
        self.assertContains(public, profile.profile_name)
        self.assertContains(public, profile.bio)
        self.assertNotContains(public, user.email)
        self.assertNotContains(public, reverse("edit_profile"))
        self.assertEqual(
            other.get(reverse("edit_profile")).context["profile_form"].instance.user_id, other_user.pk,
        )

        self.assertRedirects(submit("logout"), reverse("home"), fetch_redirect_response=False)
        self.assertRedirects(submit("login", login), reverse("home"), fetch_redirect_response=False)
        self.assertContains(client.get(profile_url), profile.profile_name)
        self.assertEqual(UserProfile.objects.filter(user=user).count(), 1)

        Session.objects.filter(session_key=client.session.session_key).delete()
        self.assertRedirects(client.get(profile_url), f"{login_url}?next={profile_url}", fetch_redirect_response=False)
        self.assertRedirects(submit("edit_profile", {
            "username": user.username, "profile_name": "Expired update",
        }), f"{login_url}?next={reverse('edit_profile')}", fetch_redirect_response=False)
        profile.refresh_from_db()
        self.assertEqual(profile.profile_name, "Integration Player")

    def test_bidirectional_friendship_lifecycle_updates_both_public_profiles(self):
        first = User.objects.create_user(username="friend-first")
        second = User.objects.create_user(username="friend-second")
        sender, receiver = Client(), Client()
        sender.force_login(first)
        receiver.force_login(second)
        first_profile = reverse("public_profile", args=[first.pk])
        second_profile = reverse("public_profile", args=[second.pk])
        send = reverse("send_friend_request", args=[second.pk])
        send_back = reverse("send_friend_request", args=[first.pk])

        for client, url in ((sender, send), (sender, send), (receiver, send_back)):
            self.assertEqual(client.post(url).status_code, 302)
        request = FriendRequest.objects.get(sender=first, receiver=second)
        self.assertEqual(FriendRequest.objects.count(), 1)
        self.assertContains(sender.get(second_profile), "Request Pending")
        self.assertContains(receiver.get(first_profile), "Accept Request")
        self.assertContains(receiver.get(reverse("friend_requests_page")), first.username)

        self.assertEqual(sender.post(reverse("decline_friend_request", args=[request.pk])).status_code, 404)
        self.assertEqual(receiver.post(reverse("cancel_friend_request", args=[request.pk])).status_code, 404)
        self.assertEqual(receiver.post(reverse("decline_friend_request", args=[request.pk])).status_code, 302)
        request.refresh_from_db()
        self.assertEqual(request.status, FriendRequest.Status.REJECTED)
        self.assertContains(receiver.get(first_profile), "Add Friend")

        self.assertEqual(receiver.post(send_back).status_code, 302)
        reverse_request = FriendRequest.objects.get(sender=second, receiver=first)
        self.assertEqual(FriendRequest.objects.count(), 1)
        self.assertEqual(receiver.post(reverse("cancel_friend_request", args=[reverse_request.pk])).status_code, 302)
        self.assertFalse(FriendRequest.objects.exists())

        self.assertEqual(sender.post(send).status_code, 302)
        request = FriendRequest.objects.get()
        self.assertEqual(receiver.post(reverse("accept_friend_request", args=[request.pk])).status_code, 302)
        self.assertContains(sender.get(second_profile), "Remove Friend")
        self.assertContains(receiver.get(first_profile), "Remove Friend")
        self.assertEqual(sender.post(reverse("remove_friend", args=[second.pk])).status_code, 302)
        self.assertFalse(FriendRequest.objects.exists())
        self.assertContains(sender.get(second_profile), "Add Friend")
        self.assertContains(receiver.get(first_profile), "Add Friend")

    def test_library_and_review_changes_feed_only_the_correct_preference_profile(self):
        first = User.objects.create_user(username="library-first")
        second = User.objects.create_user(username="library-second")
        first_client, second_client = Client(), Client()
        first_client.force_login(first)
        second_client.force_login(second)
        game = Game.objects.create(title="Core Integration Game", genre="Adventure", release_year=2020)
        detail = reverse("game_detail", args=[game.pk])
        add = reverse("add_to_library", args=[game.pk])
        edit = reverse("edit_library_entry", args=[game.pk])
        remove = reverse("remove_from_library", args=[game.pk])
        library_data = reverse("library_data")

        self.assertTrue(first_client.post(add, headers=AJAX).json()["created"])
        initial = LibraryEntry.objects.get(user=first, game=game)
        self.assertEqual(initial.status, "plan_to_play")
        status_headers = {"Accept": "application/json"}
        saved = first_client.get(detail, headers=status_headers)
        self.assertEqual(saved.json(), {"saved": True, "details_url": detail})
        self.assertIn("no-store", saved["Cache-Control"])
        self.assertEqual(second_client.get(detail, headers=status_headers).json(), {"saved": False, "details_url": None})
        self.assertEqual(Client().get(detail, headers=status_headers).status_code, 401)
        self.assertEqual(second_client.get(library_data).json()["games"], [])
        self.assertEqual(second_client.post(edit, {"status": "dropped"}, headers=AJAX).status_code, 404)

        self.assertTrue(second_client.post(add, headers=AJAX).json()["created"])
        self.assertEqual(first_client.post(edit, {"status": "completed"}, headers=AJAX).status_code, 200)
        self.assertFalse(first_client.post(add, headers=AJAX).json()["created"])
        changed = LibraryEntry.objects.get(user=first, game=game)
        self.assertEqual((changed.status, changed.added_at), ("completed", initial.added_at))

        for client, rating in ((first_client, 9), (second_client, 3)):
            self.assertEqual(client.post(detail, {"rating": rating, "comment": "Public review"}, headers=AJAX)
                             .status_code, 201)
        self.assertContains(first_client.get(reverse("profile")), "Public review")
        first_signal, = build_user_preference_profile(first).games
        second_signal, = build_user_preference_profile(second).games
        self.assertEqual((first_signal.library_status, first_signal.rating), ("completed", 9))
        self.assertEqual((second_signal.library_status, second_signal.rating), ("plan_to_play", 3))

        self.assertEqual(first_client.post(remove, headers=AJAX).status_code, 200)
        self.assertTrue(Review.objects.filter(user=first, game=game, rating=9).exists())
        review_only, = build_user_preference_profile(first).games
        self.assertEqual((review_only.library_status, review_only.rating), (None, 9))
        self.assertTrue(first_client.post(add, headers=AJAX).json()["created"])
        readded = LibraryEntry.objects.get(user=first, game=game)
        self.assertNotEqual(readded.pk, initial.pk)
        self.assertGreater(readded.added_at, initial.added_at)
        self.assertEqual(readded.status, "plan_to_play")
        self.assertEqual(len(second_client.get(library_data).json()["games"]), 1)
from unittest.mock import patch



class CatalogIntegrationTests(TestCase):
    def test_search_distinguishes_same_title_products_and_reuses_confirmed_aliases(self):
        canonical = Game.objects.create(title="Search Identity", igdb_id=7201, release_year=2020)
        confirmed(8201, 7201)
        confirmed(8202, 7202, full_game=False)
        Game.objects.create(title="Search Identity Steam Catalog", steam_id=8203, release_year=2020)
        confirmed(8203, 7203)
        with (
            patch("games.views.search_igdb_games", return_value=[
                {"id": 7201, "name": "Search Identity"},
                {"id": 7202, "name": "Search Identity"},
                {"id": 7203, "name": "Search Identity IGDB Edition"},
            ]),
            patch("games.views.search_steam_games", return_value=[
                {"id": 8201, "title": "Search Identity Renamed"},
                {"id": 8202, "title": "Search Identity"},
            ]),
        ):
            result = self.client.get(reverse("search_results"), {"q": "Search Identity", "format": "json"}).json()
        self.assertCountEqual(
            [(item["source"], item["id"]) for item in result["games"] if item["source"] != "local"],
            [("igdb", 7202), ("steam", 8202)],
        )
        self.assertEqual(len(result["games"]), 4)
        self.assertTrue(any(item["url"] == reverse("game_detail", args=[canonical.pk]) for item in result["games"]))
        self.assertEqual(Game.objects.count(), 2)
        self.assertFalse(LibraryEntry.objects.exists())

    def test_search_details_and_explicit_add_reuse_a_confirmed_identity(self):
        user = User.objects.create_user(username="catalog-integration")
        self.client.force_login(user)
        game = Game.objects.create(title="Integration Catalog", igdb_id=7101, release_year=2020)
        confirmed(8101, 7101)
        query = {"q": "Integration Catalog", "format": "json"}
        search_url = reverse("search_results")
        detail_url = reverse("game_detail", args=[game.pk])

        with (
            patch("games.views.search_igdb_games", return_value=[
                {"id": 7101, "name": game.title},
                {"id": 7102, "name": "Integration Catalog II", "cover": {"image_id": "integrationcover"}},
            ]),
            patch("games.views.search_steam_games", return_value=[{"id": 8101, "title": game.title}]),
        ):
            self.assertContains(self.client.get(search_url, {"q": query["q"]}), 'data-can-import="true"')
            results = self.client.get(search_url, query).json()["games"]
        rows = {item["title"]: item for item in results}
        self.assertEqual(len(results), 2)
        self.assertEqual(rows[game.title]["url"], detail_url)
        self.assertIn("integrationcover", rows["Integration Catalog II"]["image"])
        self.assertContains(self.client.get(detail_url), game.title)
        self.assertEqual(Game.objects.count(), 1)
        self.assertFalse(LibraryEntry.objects.exists())

        response = self.client.post(reverse("import_steam_game", args=[8101])).json()
        self.assertEqual((response["url"], response["created"]), (detail_url, False))
        game.refresh_from_db()
        self.assertEqual((game.igdb_id, game.steam_id), (7101, 8101))
        self.assertFalse(LibraryEntry.objects.exists())
        self.assertTrue(self.client.post(reverse("add_to_library", args=[game.pk]), headers=AJAX).json()["created"])
        self.assertEqual(Game.objects.count(), 1)
        self.assertEqual(LibraryEntry.objects.get(user=user).game_id, game.pk)
