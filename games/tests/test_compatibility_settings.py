from concurrent.futures import ThreadPoolExecutor
from itertools import product
from threading import Barrier, Event
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from games.forms import UserProfileForm
from games.models import CompatibilityBlock, CompatibilityConsent, CompatibilityReconsent, FriendRequest, UserProfile
from games.services.compatibility_access import (
    ComparisonUnavailable, change_sharing, sharing_state, update_sharing_mode,
)


LOCAL = {"HTTP_HOST": "localhost", "HTTP_ACCEPT": "application/json"}
MODE = UserProfile.CompatibilitySharingMode


def friendship(first, second):
    return FriendRequest.objects.create(sender=first, receiver=second, status=FriendRequest.Status.ACCEPTED)


@override_settings(DEBUG=True)
class SharingSettingsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a, cls.b, cls.c = (User.objects.create_user(username=f"settings-{index}") for index in range(3))
        cls.link = friendship(cls.a, cls.b)

    def setUp(self):
        demo = self.settings(COMPATIBILITY_DEMO_USER_IDS={self.a.pk, self.b.pk, self.c.pk})
        demo.enable()
        self.addCleanup(demo.disable)
        self.client.force_login(self.a)
        self.data_url = reverse("compatibility_data", args=[self.b.pk])
        self.details_url = reverse("compatibility_details", args=[self.b.pk])
        self.settings_url = reverse("compatibility_settings")

    def test_permission_matrix_in_both_directions(self):
        profiles = {u.pk: UserProfile.objects.create(user=u) for u in (self.a, self.b)}
        for mode_a, mode_b, grant_a, grant_b in product(MODE.values, MODE.values, (False, True), (False, True)):
            with self.subTest(a=mode_a, b=mode_b, grant_a=grant_a, grant_b=grant_b):
                for user, mode in ((self.a, mode_a), (self.b, mode_b)):
                    UserProfile.objects.filter(pk=profiles[user.pk].pk).update(compatibility_sharing_mode=mode)
                self.link.compatibility_consents.all().delete()
                for user, granted in ((self.a, grant_a), (self.b, grant_b)):
                    if granted:
                        self.link.compatibility_consents.create(user=user)
                permits = {MODE.PRIVATE: False, MODE.FRIENDS: True, MODE.INDIVIDUAL: None}
                expected = (
                    (grant_a if permits[mode_a] is None else permits[mode_a])
                    and (grant_b if permits[mode_b] is None else permits[mode_b])
                )
                self.assertEqual(sharing_state(self.link, self.a.pk)["allowed"], expected)
                self.assertEqual(sharing_state(self.link, self.b.pk)["allowed"], expected)

    def test_missing_and_default_profile_deny_even_with_old_grants(self):
        self.assertEqual(UserProfile.objects.create(user=self.a).compatibility_sharing_mode, MODE.PRIVATE)
        update_sharing_mode(self.b.pk, MODE.FRIENDS)
        self.link.compatibility_consents.create(user=self.a)
        self.assertFalse(sharing_state(self.link, self.a.pk)["allowed"])
        UserProfile.objects.filter(user=self.a).delete()
        self.assertFalse(sharing_state(self.link, self.a.pk)["allowed"])
        response = self.client.get(reverse("profile"), **LOCAL)
        self.assertContains(response, "Gaming Compatibility Sharing Settings")
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_self_only_post_and_demo_guards(self):
        def save(client=None, **data):
            return (client or self.client).post(self.settings_url, {"mode": "friends", **data}, **LOCAL)

        self.assertEqual(self.client.get(self.settings_url, **LOCAL).status_code, 405)
        self.assertEqual(save(Client()).status_code, 404)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.a)
        self.assertEqual(save(csrf).status_code, 403)
        self.assertEqual(save(mode="public").status_code, 400)
        self.assertEqual(save(user_id=self.b.pk).status_code, 400)
        for environment in ({"DEBUG": False}, {"COMPATIBILITY_DEMO_USER_IDS": {self.b.pk}}):
            with self.settings(**environment):
                self.assertEqual(save().status_code, 404)
        with patch("games.services.compatibility_access._isolated_database", return_value=False):
            self.assertEqual(save().status_code, 404)
        self.assertEqual(self.client.post(self.settings_url, {"mode": "friends"}, REMOTE_ADDR="192.0.2.1",
                                          **LOCAL).status_code, 404)
        self.assertEqual(self.client.post(self.settings_url, {"mode": "friends"}, HTTP_X_GAMEHUB_ACCOUNT=str(self.b.pk),
                                          **LOCAL).status_code, 404)
        self.assertFalse(UserProfile.objects.exists())
        response = save()
        self.assertEqual(response.json(), {"mode": "friends"})
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertFalse(UserProfile.objects.filter(user=self.b).exists())
        self.assertFalse(CompatibilityConsent.objects.exists())

    def test_routes_and_friend_controls_follow_modes_and_revocation(self):
        for user in (self.a, self.b):
            update_sharing_mode(user.pk, MODE.FRIENDS)
        profile_url = reverse("public_profile", args=[self.b.pk])
        self.assertContains(self.client.get(profile_url, **LOCAL), "View Gaming Compatibility")
        self.assertNotContains(self.client.get(profile_url, **LOCAL), "Allow comparison")
        self.assertEqual(self.client.get(self.details_url, **LOCAL).status_code, 200)
        self.assertEqual(self.client.get(self.data_url, {"page": 1}, **LOCAL).status_code, 200)
        self.assertEqual(self.client.get(reverse("compatibility_data", args=[self.c.pk]), **LOCAL).status_code, 403)
        FriendRequest.objects.create(sender=self.a, receiver=self.c)
        self.assertEqual(self.client.get(reverse("compatibility_data", args=[self.c.pk]), **LOCAL).status_code, 403)
        update_sharing_mode(self.a.pk, MODE.INDIVIDUAL)
        self.assertContains(self.client.get(profile_url, **LOCAL), "Allow comparison")
        self.assertEqual(self.client.get(self.data_url, **LOCAL).status_code, 403)
        change_sharing(self.a.pk, self.b.pk, "allow")
        self.assertEqual(self.client.get(self.data_url, **LOCAL).status_code, 200)
        change_sharing(self.a.pk, self.b.pk, "withdraw")
        self.assertEqual(self.client.get(self.data_url, **LOCAL).status_code, 403)

    def test_new_individual_mode_requires_a_fresh_grant_and_private_clears_own_only(self):
        update_sharing_mode(self.a.pk, MODE.FRIENDS)
        update_sharing_mode(self.b.pk, MODE.INDIVIDUAL)
        self.link.compatibility_consents.create(user=self.a)
        change_sharing(self.b.pk, self.a.pk, "allow")
        self.assertTrue(sharing_state(self.link, self.a.pk)["allowed"])
        update_sharing_mode(self.a.pk, MODE.INDIVIDUAL)
        self.assertFalse(sharing_state(self.link, self.a.pk)["allowed"])
        change_sharing(self.a.pk, self.b.pk, "allow")
        for mode in (MODE.INDIVIDUAL, MODE.FRIENDS):
            update_sharing_mode(self.a.pk, MODE.PRIVATE)
            self.assertFalse(sharing_state(self.link, self.a.pk)["allowed"])
            self.assertEqual(set(self.link.compatibility_consents.values_list("user_id", flat=True)), {self.b.pk})
            update_sharing_mode(self.a.pk, mode)
            self.assertEqual(sharing_state(self.link, self.a.pk)["allowed"], mode == MODE.FRIENDS)
            if mode == MODE.INDIVIDUAL:
                change_sharing(self.a.pk, self.b.pk, "allow")

    def test_legacy_block_reconsent_and_refriending_keep_withdraw_effective(self):
        for user in (self.a, self.b):
            update_sharing_mode(user.pk, MODE.FRIENDS)
        CompatibilityBlock.objects.create(blocker=self.b, blocked=self.a)  # Existing Phase F block.
        self.assertFalse(sharing_state(self.link, self.a.pk)["allowed"])
        change_sharing(self.b.pk, self.a.pk, "unblock")
        self.assertFalse(sharing_state(self.link, self.a.pk)["allowed"])
        for user, peer in ((self.a, self.b), (self.b, self.a)):
            change_sharing(user.pk, peer.pk, "allow")
        self.assertTrue(sharing_state(self.link, self.a.pk)["allowed"])
        change_sharing(self.a.pk, self.b.pk, "withdraw")
        self.assertFalse(sharing_state(self.link, self.a.pk)["allowed"])
        self.assertEqual(self.client.post(reverse("remove_friend", args=[self.b.pk]), **LOCAL).status_code, 302)
        link = friendship(self.b, self.a)
        self.assertFalse(sharing_state(link, self.a.pk)["allowed"])
        self.assertEqual(CompatibilityReconsent.objects.count(), 1)

    def test_admin_delete_requires_reconsent_for_refriended_pair(self):
        for user in (self.a, self.b):
            update_sharing_mode(user.pk, MODE.FRIENDS)
        self.client.force_login(User.objects.create_superuser(username="settings-admin"))
        url = reverse("admin:games_friendrequest_delete", args=[self.link.pk])
        self.assertEqual(self.client.post(url, {"post": "yes"}, **LOCAL).status_code, 302)
        self.assertFalse(sharing_state(friendship(self.a, self.b), self.a.pk)["allowed"])

    def test_admin_bulk_delete_marks_the_old_pair(self):
        for user in (self.a, self.b):
            update_sharing_mode(user.pk, MODE.FRIENDS)
        self.client.force_login(User.objects.create_superuser(username="settings-bulk-admin"))
        url = reverse("admin:games_friendrequest_changelist")
        response = self.client.post(url, {
            "action": "delete_selected", "_selected_action": self.link.pk, "post": "yes",
        }, **LOCAL)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(FriendRequest.objects.filter(pk=self.link.pk).exists())
        self.assertFalse(sharing_state(friendship(self.b, self.a), self.a.pk)["allowed"])

    def test_profile_edit_cannot_overwrite_a_newer_sharing_mode(self):
        update_sharing_mode(self.a.pk, MODE.FRIENDS)
        validate = UserProfileForm.is_valid

        def while_editing(form):
            result = validate(form)
            update_sharing_mode(self.a.pk, MODE.PRIVATE)
            return result

        with patch.object(UserProfileForm, "is_valid", while_editing):
            response = self.client.post(reverse("edit_profile"), {
                "username": self.a.username, "profile_name": "Updated", "bio": "",
            }, **LOCAL)
        self.assertEqual(response.status_code, 302)
        profile = UserProfile.objects.get(user=self.a)
        self.assertEqual(profile.profile_name, "Updated")
        self.assertEqual(profile.compatibility_sharing_mode, MODE.PRIVATE)

    def test_native_save_shows_feedback_on_the_profile(self):
        headers = {"HTTP_HOST": "localhost"}
        invalid = self.client.post(self.settings_url, {"mode": "bad"}, follow=True, **headers)
        self.assertContains(invalid, "Choose a valid sharing mode.")
        saved = self.client.post(self.settings_url, {"mode": "friends"}, follow=True, **headers)
        self.assertContains(saved, "Sharing settings saved.")
        self.assertIn(b"value=\"friends\"", saved.content)


class SharingSettingsConcurrencyTests(TransactionTestCase):
    def test_uses_same_serialization_for_mode_grant_withdraw_block_unblock_and_removal(self):
        for operation in ("grant", "withdraw", "block", "unblock", "remove"):
            with self.subTest(operation=operation):
                a, b = [User.objects.create_user(username=f"mutex-{operation}-{n}") for n in (1, 2)]
                update_sharing_mode(a.pk, MODE.INDIVIDUAL)
                update_sharing_mode(b.pk, MODE.FRIENDS)
                link = friendship(a, b)
                change_sharing(a.pk, b.pk, "allow")
                if operation == "unblock":
                    change_sharing(b.pk, a.pk, "block")
                client = Client()
                client.force_login(a)
                barrier = Barrier(2)

                def race(call):
                    close_old_connections()
                    try:
                        barrier.wait(timeout=10)
                        return call()
                    except ComparisonUnavailable:
                        return None
                    finally:
                        close_old_connections()

                actions = {
                    "grant": lambda: change_sharing(a.pk, b.pk, "allow"),
                    "withdraw": lambda: change_sharing(a.pk, b.pk, "withdraw"),
                    "block": lambda: change_sharing(b.pk, a.pk, "block"),
                    "unblock": lambda: change_sharing(b.pk, a.pk, "unblock"),
                    "remove": lambda: client.post(reverse("remove_friend", args=[b.pk]), **LOCAL),
                }
                with ThreadPoolExecutor(2) as pool:
                    mode = pool.submit(race, lambda: update_sharing_mode(a.pk, MODE.PRIVATE))
                    other = pool.submit(race, actions[operation])
                    mode.result(timeout=30)
                    response = other.result(timeout=30)
                if operation == "remove":
                    self.assertEqual(response.status_code, 302)
                    link = friendship(a, b)
                self.assertFalse(CompatibilityConsent.objects.filter(user=a).exists())
                self.assertFalse(sharing_state(link, a.pk)["allowed"])
                if operation in ("block", "unblock", "remove"):
                    self.assertTrue(CompatibilityReconsent.objects.filter(first_user=a, second_user=b).exists())

    @override_settings(DEBUG=True)
    def test_in_flight_data_and_pagination_recheck_mode_before_response(self):
        from games.services.compatibility_profile import build_compatibility_profiles

        a = User.objects.create_user(username="request-a")
        b = User.objects.create_user(username="request-b")
        friendship(a, b)
        client = Client()
        client.force_login(a)
        with self.settings(COMPATIBILITY_DEMO_USER_IDS={a.pk, b.pk}):
            for params in ({}, {"page": 1}):
                for user in (a, b):
                    update_sharing_mode(user.pk, MODE.FRIENDS)
                loaded, recheck = Event(), Event()

                def paused(*args, **kwargs):
                    result = build_compatibility_profiles(*args, **kwargs)
                    loaded.set()
                    if not recheck.wait(timeout=10):
                        raise TimeoutError("Timed out waiting for the mode change")
                    return result

                def request():
                    close_old_connections()
                    try:
                        return client.get(reverse("compatibility_data", args=[b.pk]), params, **LOCAL)
                    finally:
                        close_old_connections()

                with patch("games.compatibility_views.build_compatibility_profiles", side_effect=paused):
                    with ThreadPoolExecutor(1) as pool:
                        pending = pool.submit(request)
                        try:
                            self.assertTrue(loaded.wait(timeout=10))
                            update_sharing_mode(b.pk, MODE.PRIVATE)
                        finally:
                            recheck.set()
                        response = pending.result(timeout=20)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("common_games", response.json())

    def test_forward_and_rollback_preserve_existing_rows_and_add_private_default(self):
        old = [("games", "0020_gaming_compatibility")]
        latest = [("games", "0021_compatibility_sharing_settings")]
        current = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(current))
        MigrationExecutor(connection).migrate(old)
        profiles = MigrationExecutor(connection).loader.project_state(old).apps.get_model("games", "UserProfile")
        a = User.objects.create_user(username="old-profile")
        b = User.objects.create_user(username="other-old-profile")
        profile = profiles.objects.create(user_id=a.pk, profile_name="Preserved", bio="Profile data")
        link = friendship(a, b)
        CompatibilityConsent.objects.create(user=a, friendship=link)
        with connection.cursor() as cursor:
            columns = {}
            for table in connection.introspection.table_names():
                if table.startswith("games_") or table == "auth_user":
                    columns[table] = ", ".join(
                        connection.ops.quote_name(col.name) for col in connection.introspection.get_table_description(cursor, table)
                    )

        def snapshot():
            with connection.cursor() as cursor:
                return {table: cursor.execute(f'SELECT {fields} FROM "{table}" ORDER BY 1').fetchall()
                        for table, fields in columns.items()}

        before = snapshot()
        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(snapshot(), before)
        self.assertEqual(UserProfile.objects.get(pk=profile.pk).compatibility_sharing_mode, MODE.PRIVATE)
        self.assertFalse(CompatibilityReconsent.objects.exists())
        with self.assertRaises(IntegrityError), transaction.atomic():
            UserProfile.objects.filter(pk=profile.pk).update(compatibility_sharing_mode="everyone")
        CompatibilityReconsent.objects.create(first_user=a, second_user=b)
        for left, right in ((a, b), (b, a), (a, a)):
            with self.assertRaises(IntegrityError), transaction.atomic():
                CompatibilityReconsent.objects.create(first_user=left, second_user=right)
        self.assertEqual(connection.cursor().execute("PRAGMA foreign_key_check").fetchall(), [])
        MigrationExecutor(connection).migrate(old)
        self.assertEqual(snapshot(), before)
        self.assertNotIn(CompatibilityReconsent._meta.db_table, connection.introspection.table_names())
