import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.admin.models import LogEntry
from django.core.exceptions import PermissionDenied
from django.db import OperationalError, connection
from django.test import TransactionTestCase

from games.services.community_actions import StaleSubmission
from games.services.teammate_actions import change_participation, edit_listing, submit_request
from games.services.teammate_moderation import report_listing, review_item
from games.teammate_models import ParticipationState, TeamListing, TeamReport

from .test_teammate_moderation import LOCAL, ModerationFixture


class TeamReliabilityTests(ModerationFixture, TransactionTestCase):
    def race(self, first, second):
        start = Barrier(2, timeout=10)

        def run(action):
            try:
                start.wait()
                return action()
            except StaleSubmission:
                return None
            finally:
                connection.close()

        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(run, (first, second)))

    def test_conflicting_decisions_and_edits_apply_only_once(self):
        def decide(decision):
            return review_item(self.moderator, TeamListing, self.team.pk, decision, self.team.updated_at)

        results = self.race(lambda: decide("approved"), lambda: decide("rejected"))
        self.assertEqual(results.count(None), 1)
        self.assertEqual(LogEntry.objects.count(), 1)
        self.team.refresh_from_db()

        def revise(title):
            return edit_listing(self.owner, self.team.pk, replace(self.draft, title=title),
                                {"support": 1}, self.team.updated_at)

        results = self.race(lambda: revise("First edit"), lambda: revise("Second edit"))
        self.assertEqual(results.count(None), 1)
        self.team.refresh_from_db()
        self.assertEqual(self.team.title, next(result.title for result in results if result))
        self.assertEqual(self.team.moderation_status, "pending")

    def test_duplicate_reports_and_concurrent_resolution(self):
        self.approve()

        def submit():
            return report_listing(self.player, self.team.pk, "spam", self.team.updated_at)

        self.assertCountEqual(self.race(submit, submit), [True, False])
        report = TeamReport.objects.get()

        def resolve(decision):
            return review_item(self.moderator, TeamReport, report.pk, decision, self.team.updated_at)

        results = self.race(lambda: resolve("dismissed"), lambda: resolve("upheld"))
        self.assertEqual(results.count(None), 1)
        report.refresh_from_db()
        self.team.refresh_from_db()
        self.assertIn((report.status, self.team.moderation_status), [("dismissed", "approved"), ("upheld", "rejected")])

    def test_leave_and_approve_share_a_single_place(self):
        self.approve()
        first, second = [submit_request(user, self.team.pk, "support", uuid4(), self.team.updated_at)
                         for user in (self.player, self.staff)]

        def accept(entry):
            return change_participation(self.owner, self.team.pk, entry.pk, ParticipationState.ACCEPTED)

        accept(first)
        left, accepted = self.race(
            lambda: change_participation(self.player, self.team.pk, first.pk, ParticipationState.LEFT),
            lambda: accept(second),
        )
        self.assertEqual(left.status, ParticipationState.LEFT)
        if accepted is None:
            self.assertFalse(self.team.participations.filter(status=ParticipationState.ACCEPTED).exists())
            accept(second)
        member = self.team.participations.get(status=ParticipationState.ACCEPTED)
        self.assertEqual((member.pk, member.position_id), (second.pk, left.position_id))

    def test_stale_account_cannot_write_after_deactivation(self):
        self.approve()
        type(self.player).objects.filter(pk=self.player.pk).update(is_active=False)
        with self.assertRaises(PermissionDenied):
            self.report()
        self.assertFalse(TeamReport.objects.exists())

    def test_locked_database_returns_retry_then_success(self):
        self.approve()
        payload = {"revision": self.team.updated_at, "category": "spam"}
        db = connection.settings_dict
        with patch.dict(db["OPTIONS"], timeout=0.01), closing(sqlite3.connect(db["NAME"], uri=True)) as other:
            connection.close()
            other.execute("BEGIN IMMEDIATE")
            try:
                response = self.client.post(self.report_url, payload, HTTP_ACCEPT="application/json", **LOCAL)
            finally:
                other.rollback()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "1")
        self.assertIn("try again", response.json()["error"])
        self.assertFalse(TeamReport.objects.exists())
        self.assertEqual(self.client.post(self.report_url, payload, **LOCAL).status_code, 302)
        self.assertEqual(TeamReport.objects.count(), 1)

    def test_other_database_errors_are_not_exposed_in_debug_mode(self):
        self.approve()
        payload = {"revision": self.team.updated_at, "category": "spam"}
        with patch("games.teammate_views.report_listing", side_effect=OperationalError("private detail")):
            response = self.client.post(self.report_url, payload, HTTP_X_REQUESTED_WITH="XMLHttpRequest", **LOCAL)
        self.assertNotContains(response, "private detail", status_code=500)
        self.assertEqual(set(response.json()), {"error"})
        self.assertFalse(TeamReport.objects.exists())
