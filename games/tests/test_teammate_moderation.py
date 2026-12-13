from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.test import Client, TestCase
from django.urls import reverse

from games.community_models import CommunityReport, Moderation
from games.services.community_actions import InvalidInput, StaleSubmission
from games.services.teammate_actions import create_listing, edit_listing, submit_request
from games.services.teammate_moderation import report_listing, review_item
from games.teammate_models import ParticipationState, TeamListing, TeamReport

from .test_teammate_foundation import game, make_draft, setup_demo


LOCAL = {"HTTP_HOST": "localhost"}


class ModerationFixture:
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user(username="demo-owner")
        self.player = User.objects.create_user(username="demo-reporter")
        self.moderator = User.objects.create_superuser(username="demo-moderator")
        self.staff = User.objects.create_user(username="demo-staff", is_staff=True)
        setup_demo(self, self.owner, self.player, self.moderator, self.staff)
        self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        self.draft = make_draft(game("Practice game"))
        self.team = create_listing(self.owner, self.draft, {"support": 1}, uuid4())
        self.details = reverse("teammates:detail", args=[self.team.pk])
        self.report_url = reverse("teammates:report", args=[self.team.pk])
        self.client.force_login(self.player)

    def approve(self):
        self.team = review_item(self.moderator, TeamListing, self.team.pk, Moderation.APPROVED, self.team.updated_at)

    def report(self):
        report_listing(self.player, self.team.pk, "spam", self.team.updated_at)
        return TeamReport.objects.get()

    def edit(self):
        updated = replace(self.draft, title="New version")
        self.team = edit_listing(self.owner, self.team.pk, updated, {"support": 1}, self.team.updated_at)


class TeamModerationTests(ModerationFixture, TestCase):
    def test_edit_requires_fresh_moderation_and_stale_decisions_fail(self):
        before = self.team.updated_at
        self.approve()
        current = self.team.updated_at
        self.assertContains(self.client.get(self.details, **LOCAL), "Report listing")
        self.edit()
        self.assertEqual(self.team.moderation_status, Moderation.PENDING)
        self.assertEqual(self.client.get(self.details, **LOCAL).status_code, 404)
        for revision in (before, current):
            with self.assertRaises(StaleSubmission):
                review_item(self.moderator, TeamListing, self.team.pk, Moderation.REJECTED, revision)
        self.approve()
        self.assertContains(self.client.get(self.details, **LOCAL), "New version")
        self.assertEqual(self.client.post(self.report_url, {"revision": current, "category": "spam"}, **LOCAL).status_code, 409)
        self.assertFalse(TeamReport.objects.exists())

    def test_report_visibility_csrf_replay_and_new_version(self):
        payload = {"revision": self.team.updated_at, "category": "spam"}
        self.assertEqual(self.client.post(self.report_url, payload, **LOCAL).status_code, 404)
        self.approve()
        payload["revision"] = self.team.updated_at
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.player)
        self.assertEqual(csrf.post(self.report_url, payload, **LOCAL).status_code, 403)
        self.assertEqual(self.client.get(self.report_url, **LOCAL).status_code, 405)
        self.assertEqual(self.client.post(self.report_url, {**payload, "category": "bad"}, **LOCAL).status_code, 400)
        for category in ("spam", "other"):
            response = self.client.post(self.report_url, {**payload, "category": category}, follow=True, **LOCAL)
            self.assertContains(response, "You reported this version")
            self.assertNotContains(response, "Send report")
        self.assertEqual(TeamReport.objects.get().category, "spam")
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(self.details, **LOCAL), "Report listing")
        self.assertEqual(self.client.post(self.report_url, payload, **LOCAL).status_code, 404)
        self.edit()
        self.approve()
        self.assertTrue(report_listing(self.player, self.team.pk, "other", self.team.updated_at))
        self.assertEqual(TeamReport.objects.count(), 2)

    def test_upholding_hides_listing_and_cancels_pending_atomically(self):
        self.approve()
        request = submit_request(self.player, self.team.pk, "support", uuid4(), self.team.updated_at)
        report = self.report()
        with patch.object(TeamReport, "save", side_effect=RuntimeError("Rollback test")):
            with self.assertRaises(RuntimeError):
                review_item(self.moderator, TeamReport, report.pk, "upheld", self.team.updated_at)
        self.team.refresh_from_db()
        request.refresh_from_db()
        self.assertEqual(request.status, ParticipationState.PENDING)
        self.assertEqual(self.team.moderation_status, Moderation.APPROVED)
        self.assertEqual(LogEntry.objects.count(), 1)
        review_item(self.moderator, TeamReport, report.pk, "upheld", self.team.updated_at)
        request.refresh_from_db()
        self.assertEqual(request.status, ParticipationState.CANCELLED)
        self.assertEqual(self.client.get(self.details, **LOCAL).status_code, 404)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("teammates:my_listings"), {"status": "rejected"}, **LOCAL), "Needs changes")
        self.assertContains(self.client.get(self.details, **LOCAL), "edit and resubmit")

    def test_stale_report_can_only_be_closed_without_touching_the_revised_listing(self):
        self.approve()
        report = self.report()
        self.edit()
        self.approve()
        for revision in (report.listing_revision, self.team.updated_at):
            with self.assertRaises(StaleSubmission):
                review_item(self.moderator, TeamReport, report.pk, "upheld", revision)
        review_item(self.moderator, TeamReport, report.pk, "dismissed", self.team.updated_at)
        with self.assertRaises(StaleSubmission):
            review_item(self.moderator, TeamReport, report.pk, "upheld", self.team.updated_at)
        self.team.refresh_from_db()
        self.assertEqual(self.team.moderation_status, Moderation.APPROVED)

    def test_self_review_invalid_status_and_untrusted_text_are_blocked(self):
        User.objects.filter(pk=self.owner.pk).update(is_staff=True, is_superuser=True)
        with self.assertRaises(Http404):
            review_item(self.owner, TeamListing, self.team.pk, "approved", self.team.updated_at)
        with self.assertRaises(PermissionDenied):
            review_item(self.staff, TeamListing, self.team.pk, "approved", self.team.updated_at)
        with self.assertRaises(InvalidInput):
            review_item(self.moderator, TeamListing, self.team.pk, "unknown", self.team.updated_at)
        TeamListing.objects.filter(pk=self.team.pk).update(title="<script>invalid()</script>")
        with self.assertRaises(ValidationError):
            self.approve()
        self.assertFalse(LogEntry.objects.exists())


class TeamAdminTests(ModerationFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.queue = reverse("admin:games_teamlisting_changelist")
        self.reports = reverse("admin:games_teamreport_changelist")
        self.review = reverse("admin:games_teamlisting_change", args=[self.team.pk])
        self.client.force_login(self.moderator)

    def grant(self, *permissions):
        self.staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="games", codename__in=permissions))

    def test_moderation_pages_include_session_revalidation(self):
        self.approve()
        report = self.report()
        self.client.force_login(self.staff)
        self.grant("view_teamlisting", "view_teamreport")
        for path in (self.queue, self.reports, self.review,
                     reverse("admin:games_teamreport_change", args=[report.pk])):
            with self.subTest(path=path):
                response = self.client.get(path, **LOCAL)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertContains(response, "games/js/teammates-session.js", count=1)

    def test_staff_permissions_filters_readonly_and_safe_approval(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.queue, **LOCAL).status_code, 403)
        self.grant("view_teamlisting")
        for params in ({"q": "Practice game"}, {"moderation_status__exact": "pending"}, {"lifecycle__exact": "open"}):
            self.assertContains(self.client.get(self.queue, params, **LOCAL), self.team.title)
        self.assertNotContains(self.client.get(self.queue, {"q": "Absent"}, **LOCAL), self.team.title)
        self.assertEqual(self.client.get(self.queue, {"owner__username": "demo"}, **LOCAL).status_code, 400)
        readonly = self.client.get(self.review, **LOCAL)
        self.assertContains(readonly, self.team.title)
        self.assertNotContains(readonly, 'name="decision"')
        self.assertNotContains(readonly, self.owner.username)
        data = {"decision": "approved", "revision": self.team.updated_at, "title": "Tampered", "owner": self.staff.pk}
        self.assertEqual(self.client.post(self.review, data, **LOCAL).status_code, 403)
        self.grant("change_teamlisting")
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.staff)
        self.assertEqual(csrf.post(self.review, data, **LOCAL).status_code, 403)
        self.assertEqual(self.client.post(self.review, {"decision": "approved"}, **LOCAL).status_code, 400)
        self.assertEqual(self.client.post(self.review, data, **LOCAL).status_code, 302)
        self.assertEqual(self.client.post(self.review, data, **LOCAL).status_code, 409)
        self.team.refresh_from_db()
        self.assertEqual((self.team.title, self.team.owner_id, self.team.moderation_status),
                         (self.draft.title, self.owner.pk, Moderation.APPROVED))
        self.assertEqual(self.client.get(self.reports, **LOCAL).status_code, 403)
        self.assertEqual(self.client.post(self.queue, {"action": "delete_selected"}, **LOCAL).status_code, 405)
        for path in ("add/", f"{self.team.pk}/delete/", f"{self.team.pk}/history/"):
            self.assertEqual(self.client.post(self.queue + path, **LOCAL).status_code, 404)

    def test_admin_report_queue_preserves_reporter_privacy_and_checks_both_permissions(self):
        self.approve()
        report = self.report()
        url = reverse("admin:games_teamreport_change", args=[report.pk])
        self.client.force_login(self.staff)
        self.grant("view_teamlisting", "change_teamreport")
        page = self.client.get(self.reports, {"q": "Practice", "status__exact": "pending"}, **LOCAL)
        self.assertContains(page, url)
        self.assertNotContains(page, self.player.username)
        self.assertEqual(self.client.get(self.reports, {"reporter__id__exact": self.player.pk}, **LOCAL).status_code, 400)
        detail = self.client.get(url, **LOCAL)
        self.assertNotContains(detail, self.player.username)
        self.assertContains(detail, "Dismiss report")
        self.assertNotContains(detail, 'value="upheld"')
        data = {"decision": "upheld", "revision": self.team.updated_at}
        self.assertEqual(self.client.post(url, data, **LOCAL).status_code, 403)
        self.grant("change_teamlisting")
        self.assertEqual(self.client.post(url, data, **LOCAL).status_code, 302)
        self.assertEqual(self.client.post(url, data, **LOCAL).status_code, 409)
        self.team.refresh_from_db()
        report.refresh_from_db()
        self.assertEqual(report.status, CommunityReport.State.UPHELD)
        self.assertEqual(self.team.moderation_status, Moderation.REJECTED)

    def test_admin_escapes_listing_and_rejects_stale_review_and_own_reports(self):
        self.approve()
        report = self.report()
        url = reverse("admin:games_teamreport_change", args=[report.pk])
        self.edit()
        self.assertContains(self.client.get(url, **LOCAL), "earlier version")
        self.assertEqual(self.client.post(url, {"decision": "dismissed", "revision": report.listing_revision},
                                          **LOCAL).status_code, 409)
        TeamListing.objects.filter(pk=self.team.pk).update(title="<script>test()</script>")
        for path in (self.queue, self.review, url):
            page = self.client.get(path, **LOCAL)
            self.assertContains(page, "&lt;script&gt;test()&lt;/script&gt;")
            self.assertNotContains(page, "<script>test()</script>")
        for account in (self.player, self.owner):
            User.objects.filter(pk=account.pk).update(is_superuser=True, is_staff=True)
            self.client.force_login(account)
            self.assertEqual(self.client.get(url, **LOCAL).status_code, 404)
            self.assertEqual(self.client.post(url, {"decision": "dismissed", "revision": self.team.updated_at},
                                              **LOCAL).status_code, 404)

    def test_admin_denies_outsiders_and_phase_g_before_reading_any_team_table(self):
        from django.conf import settings
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def denied():
            with CaptureQueriesContext(connection) as captured:
                for url in (self.queue, self.review, self.reports):
                    self.assertEqual(self.client.get(url, **LOCAL).status_code, 404)
                    self.assertEqual(self.client.post(url, {"decision": "approved", "revision": self.team.updated_at},
                                                      **LOCAL).status_code, 404)
                self.assertNotContains(self.client.get(reverse("admin:index"), **LOCAL), self.queue)
            self.assertFalse(any("games_teamlisting" in q["sql"] or "games_teamreport" in q["sql"] for q in captured))

        with self.settings(COMMUNITY_DEMO=replace(settings.COMMUNITY_DEMO, teammates_enabled=False)):
            denied()
        with self.settings(COMMUNITY_DEMO=None):
            denied()
        self.client.force_login(User.objects.create_superuser(username="outside-demo"))
        denied()
