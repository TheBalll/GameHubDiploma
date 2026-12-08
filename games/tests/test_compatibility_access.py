from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from games.models import (
    CompatibilityBlock, CompatibilityConsent, CompatibilityReport, FriendRequest, Game, IgdbFeatureName,
    IgdbGameMetadata, LibraryEntry, Review, SteamAccount, SteamIgdbIdentity, SteamIntegrationGate, SteamProduct, UserProfile,
)
from games.services.compatibility_access import ComparisonUnavailable, change_sharing, sharing_state, update_sharing_mode


LOCAL = {"HTTP_HOST": "localhost", "HTTP_ACCEPT": "application/json"}
ACCEPTED = FriendRequest.Status.ACCEPTED


@override_settings(DEBUG=True)
class CompatibilityAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.first = User.objects.create_user(username="compatibility-first")
        cls.second = User.objects.create_user(username="compatibility-second")
        cls.outside = User.objects.create_user(username="compatibility-outside")
        cls.staff = User.objects.create_superuser(username="compatibility-moderator")
        cls.friendship = FriendRequest.objects.create(sender=cls.first, receiver=cls.second, status=ACCEPTED)
        for participant in (cls.first, cls.second):
            update_sharing_mode(participant.pk, "individual")

    def setUp(self):
        guard = self.settings(COMPATIBILITY_DEMO_USER_IDS={self.first.pk, self.second.pk, self.staff.pk})
        guard.enable()
        self.addCleanup(guard.disable)
        self.client.force_login(self.first)
        self.second_client = Client()
        self.second_client.force_login(self.second)

    def change(self, action, client=None, peer=None, **data):
        path = reverse("compatibility_change", args=[(peer or self.second).pk])
        return (client or self.client).post(path, {"action": action, **data}, **LOCAL)

    def state(self):
        return sharing_state(self.friendship, self.first.pk)

    def allow_both(self):
        self.assertEqual(self.change("allow").status_code, 200)
        self.assertEqual(self.change("allow", self.second_client, self.first).status_code, 200)

    def test_isolated_demo_guard_has_no_default_public_access(self):
        self.assertEqual(self.change("allow", Client()).status_code, 404)
        self.assertEqual(self.change("allow", peer=self.outside).status_code, 404)
        self.assertEqual(self.change("allow", peer=self.first).status_code, 404)
        with self.settings(COMPATIBILITY_DEMO_USER_IDS=set()):
            self.assertEqual(self.change("allow").status_code, 404)
        with self.settings(DEBUG=False):
            self.assertEqual(self.change("allow").status_code, 404)
        with patch("games.services.compatibility_access._isolated_database", return_value=False):
            self.assertEqual(self.change("allow").status_code, 404)
        path = reverse("compatibility_change", args=[self.second.pk])
        self.assertEqual(self.client.post(path, {"action": "allow"}, REMOTE_ADDR="192.0.2.5", **LOCAL).status_code, 404)
        self.assertEqual(self.client.post(
            path, {"action": "allow"}, HTTP_X_FORWARDED_FOR="192.0.2.5", **LOCAL,
        ).status_code, 404)
        self.assertFalse(CompatibilityConsent.objects.exists())

    def test_post_csrf_and_accepted_pair_required(self):
        path = reverse("compatibility_change", args=[self.second.pk])
        self.assertEqual(self.client.get(path, **LOCAL).status_code, 405)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.first)
        self.assertEqual(csrf.post(path, {"action": "allow"}, **LOCAL).status_code, 403)
        FriendRequest.objects.filter(pk=self.friendship.pk).update(status=FriendRequest.Status.PENDING)
        self.assertEqual(self.change("allow").status_code, 403)
        self.friendship.delete()
        self.assertEqual(self.change("allow").status_code, 403)

    def test_consent_is_mutual_and_only_the_current_member_can_change_it(self):
        self.assertFalse(self.state()["allowed"])
        self.assertEqual(self.change("allow", user_id=self.second.pk).status_code, 200)
        self.assertEqual(set(self.friendship.compatibility_consents.values_list("user_id", flat=True)), {self.first.pk})
        self.assertFalse(self.state()["allowed"])
        self.allow_both()
        self.assertEqual(self.friendship.compatibility_consents.count(), 2)
        self.assertTrue(self.state()["allowed"])
        self.assertEqual(self.change("withdraw", user_id=self.second.pk).status_code, 200)
        self.assertFalse(self.state()["allowed"])
        self.assertEqual(set(self.friendship.compatibility_consents.values_list("user_id", flat=True)), {self.second.pk})

    def test_directional_block_invalidates_both_grants_and_survives_refriending(self):
        self.allow_both()
        self.assertEqual(self.change("block", self.second_client, self.first).status_code, 200)
        self.assertEqual(self.change("block", self.second_client, self.first).status_code, 200)
        self.assertEqual(CompatibilityBlock.objects.count(), 1)
        self.assertFalse(self.friendship.compatibility_consents.exists())
        self.assertEqual(self.state(), {"allowed": False, "own_consent": False, "own_block": False, "can_allow": False})
        self.assertEqual(self.change("unblock").status_code, 200)
        self.assertEqual(self.change("allow").status_code, 403)
        self.assertEqual(self.client.post(reverse("remove_friend", args=[self.second.pk]), **LOCAL).status_code, 302)
        self.friendship = FriendRequest.objects.create(sender=self.second, receiver=self.first, status=ACCEPTED)
        self.assertEqual(self.change("allow").status_code, 403)
        self.assertEqual(self.change("unblock", self.second_client, self.first).status_code, 200)
        self.assertFalse(self.state()["allowed"])
        self.allow_both()
        self.assertTrue(self.state()["allowed"])

    def test_admin_edits_invalidate_grants_even_when_the_pair_is_restored(self):
        self.allow_both()
        admin = Client()
        admin.force_login(self.staff)
        url = reverse("admin:games_friendrequest_change", args=[self.friendship.pk])
        for state in (FriendRequest.Status.PENDING, ACCEPTED):
            result = admin.post(url, {
                "sender": self.first.pk, "receiver": self.second.pk, "status": state, "_save": "Save",
            }, **LOCAL)
            self.assertEqual(result.status_code, 302)
        self.assertFalse(self.friendship.compatibility_consents.exists())
        self.allow_both()
        result = admin.post(url, {
            "sender": self.first.pk, "receiver": self.outside.pk, "status": ACCEPTED, "_save": "Save",
        }, **LOCAL)
        self.assertEqual(result.status_code, 302)
        self.assertFalse(self.friendship.compatibility_consents.exists())

    def test_report_is_idempotent_category_validated_and_staff_only(self):
        self.assertEqual(self.change("report", category="private text").status_code, 400)
        for _ in range(2):
            response = self.change("report", category=CompatibilityReport.Category.OTHER, reporter_id=self.outside.pk)
            self.assertEqual(response.json(), {"success": True})
            self.assertIn("no-store", response.headers["Cache-Control"])
        report = CompatibilityReport.objects.get()
        self.assertEqual((report.reporter_id, report.reported_id, report.status), (
            self.first.pk, self.second.pk, CompatibilityReport.Status.OPEN,
        ))
        url = reverse("admin:games_compatibilityreport_change", args=[report.pk])
        self.assertNotEqual(self.second_client.get(url, **LOCAL).status_code, 200)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url, **LOCAL).status_code, 200)
        self.assertEqual(self.client.post(url, {"status": "reviewed", "reporter": self.outside.pk}, **LOCAL).status_code, 302)
        report.refresh_from_db()
        self.assertEqual((report.reporter_id, report.status), (self.first.pk, "reviewed"))

    def test_native_report_confirms_receipt_only_to_the_submitter(self):
        response = self.client.post(reverse("compatibility_change", args=[self.second.pk]), {
            "action": "report", "category": CompatibilityReport.Category.OTHER,
        }, follow=True, HTTP_HOST="localhost")
        self.assertContains(response, '<p role="status">Your report was received.</p>', html=True)
        self.assertEqual(CompatibilityReport.objects.filter(reporter=self.first, reported=self.second).count(), 1)
        self.assertNotContains(
            self.second_client.get(reverse("public_profile", args=[self.first.pk]), HTTP_HOST="localhost"),
            "Your report was received.",
        )


class CompatibilityConcurrencyTests(TransactionTestCase):
    def test_block_and_grant_serialize_and_cannot_leave_permission(self):
        first = User.objects.create_user(username="parallel-first")
        second = User.objects.create_user(username="parallel-second")
        friendship = FriendRequest.objects.create(sender=first, receiver=second, status=ACCEPTED)
        for participant in (first, second):
            update_sharing_mode(participant.pk, "individual")
        change_sharing(second.pk, first.pk, "allow")
        start = Barrier(2)

        def act(user_id, target, action):
            close_old_connections()
            try:
                start.wait(timeout=5)
                try:
                    change_sharing(user_id, target, action)
                    return True
                except ComparisonUnavailable:
                    return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            grant = pool.submit(act, first.pk, second.pk, "allow")
            block = pool.submit(act, second.pk, first.pk, "block")
            self.assertTrue(block.result(timeout=30))
            grant.result(timeout=30)
        self.assertFalse(friendship.compatibility_consents.exists())
        self.assertFalse(sharing_state(friendship, first.pk)["allowed"])

    def test_forward_and_reverse_migration_preserve_existing_data_and_enforce_constraints(self):
        old = [("games", "0019_steam_auto_sync")]
        latest = [("games", "0020_gaming_compatibility")]
        current = MigrationExecutor(connection).loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(current))
        MigrationExecutor(connection).migrate(old)

        first = User.objects.create_user(username="migration-first")
        second = User.objects.create_user(username="migration-second")
        friendship = FriendRequest.objects.create(sender=first, receiver=second, status=ACCEPTED)
        game = Game.objects.create(title="Preserved", release_year=2025, igdb_id=90, steam_id=91)
        historical_profile = MigrationExecutor(connection).loader.project_state(old).apps.get_model("games", "UserProfile")
        historical_profile.objects.create(user_id=first.pk, profile_name="Preserved profile")
        LibraryEntry.objects.create(user=first, game=game, status="completed")
        Review.objects.create(user=first, game=game, rating=9, comment="Preserved review")
        account = SteamAccount.objects.create(user=first, steam_id="123")
        account.owned_games.create(steam_app_id=91, name=game.title, game=game, playtime_minutes=101)
        metadata = IgdbGameMetadata.objects.create(igdb_id=90, genres=[6])
        SteamIgdbIdentity.objects.create(steam_app_id=91, metadata=metadata, status="matched", last_checked=timezone.now())
        SteamProduct.objects.create(steam_app_id=91, product_type="game")
        SteamIntegrationGate.objects.create(key="owned_games")

        old_tables = [table for table in connection.introspection.table_names()
                      if table == "auth_user" or table.startswith("games_")]

        def established_data():
            return {
                table: connection.cursor().execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall()
                for table in old_tables
            }

        before = established_data()

        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(established_data(), before)
        self.assertFalse(CompatibilityConsent.objects.exists())
        self.assertFalse(CompatibilityBlock.objects.exists())
        self.assertFalse(IgdbFeatureName.objects.exists())
        grant = CompatibilityConsent.objects.create(friendship=friendship, user=first)
        block = CompatibilityBlock.objects.create(blocker=first, blocked=second)
        for operation, values in (
            (CompatibilityConsent, {"friendship": friendship, "user": first}),
            (CompatibilityBlock, {"blocker": first, "blocked": second}),
            (CompatibilityBlock, {"blocker": first, "blocked": first}),
        ):
            with self.assertRaises(IntegrityError), transaction.atomic():
                operation.objects.create(**values)
        self.assertEqual(CompatibilityReport.objects.create(
            reporter=first, reported=second, category="other",
        ).status, "open")
        self.assertEqual(connection.cursor().execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(CompatibilityConsent.objects.get(pk=grant.pk).friendship_id, friendship.pk)
        self.assertEqual(CompatibilityBlock.objects.get(pk=block.pk).blocked_id, second.pk)

        MigrationExecutor(connection).migrate(old)
        self.assertEqual(established_data(), before)
        self.assertTrue(Game.objects.filter(pk=game.pk, title="Preserved").exists())
        self.assertTrue(FriendRequest.objects.filter(pk=friendship.pk, status=ACCEPTED).exists())
        self.assertEqual(User.objects.filter(pk__in=[first.pk, second.pk]).count(), 2)
        self.assertNotIn(CompatibilityConsent._meta.db_table, connection.introspection.table_names())
