from datetime import timedelta

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from games.models import Game, Community, CommunityEvent, CommunityMembership
from games.services.group_events import SOFIA


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class GroupEventsTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.leader = User.objects.create_user(username="host")
        self.reader = User.objects.create_user(username="player")
        self.client.force_login(self.leader)
        self.game = Game.objects.create(title="Example", release_year=2024)
        self.row = Community.objects.create(game=self.game, name="Example", slug="first")
        for user in (self.leader, self.reader):
            CommunityMembership.objects.create(community=self.row, user=user)
        membership = CommunityMembership.objects.get(user=self.leader)
        membership.role = "leader"
        membership.role_assigned_at = membership.last_leader_activity_at = timezone.now()
        membership.save()
        self.url = reverse("game_group", args=[self.game.pk])
        self.date = (timezone.now().astimezone(SOFIA) + timedelta(days=4)).replace(
            hour=16, minute=30, second=0, microsecond=0)
        self.data = dict(action="create_event", title="Strategy workshop", category="strategy",
                         scheduled_at=self.date.strftime("%Y-%m-%dT%H:%M"), age_category="all_ages",
                         supervision="facilitated_demo", description="Discuss playing styles.")

    def create(self):
        self.assertEqual(self.client.post(self.url, self.data).status_code, 302)
        return CommunityEvent.objects.get()

    def test_publication_and_retries(self):
        event = self.create()
        self.assertEqual(event.scheduled_at, self.date)
        self.assertEqual(event.game, self.game)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 400)
        self.assertEqual(CommunityEvent.objects.count(), 1)
        self.client.force_login(self.reader)
        page = self.client.get(self.url)
        self.assertContains(page, "Strategy workshop")
        self.assertContains(page, "16:30")
        self.assertNotContains(page, "Create event")
        self.assertNotContains(page, "Cancel event")

    def test_permissions(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.client.force_login(self.leader)
        self.row.communitymembership_set.filter(user=self.leader).delete()
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.assertFalse(CommunityEvent.objects.exists())

    def test_invalid_event(self):
        for value in [dict(scheduled_at="2001-01-01T10:00"), dict(description="https://example.com")]:
            response = self.client.post(self.url, {**self.data, **value})
            self.assertContains(response, "errorlist", status_code=400)
        self.assertFalse(CommunityEvent.objects.exists())

    def test_scope_and_cancellation(self):
        event = self.create()
        cancel = dict(action="cancel_event", event_id=event.pk, revision=event.updated_at.isoformat())
        other = Game.objects.create(title="Other", release_year=2023)
        row = Community.objects.create(game=other, name="Other", slug="other")
        CommunityMembership.objects.create(community=row, user=self.leader, role="leader",
                                           role_assigned_at=timezone.now(), last_leader_activity_at=timezone.now())
        url = reverse("game_group", args=[other.pk])
        self.assertNotContains(self.client.get(url), event.title)
        self.assertEqual(self.client.post(url, cancel).status_code, 404)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(self.url, cancel).status_code, 403)
        self.client.force_login(self.leader)
        self.assertEqual(self.client.post(self.url, cancel).status_code, 302)
        self.assertEqual(self.client.post(self.url, cancel).status_code, 409)
        page = self.client.get(self.url)
        self.assertContains(page, "Cancelled")
        self.assertFalse(page.context["upcoming_events"])

    def test_visibility(self):
        event = self.create()
        for status in ("pending", "rejected"):
            CommunityEvent.objects.update(moderation_status=status)
            self.assertNotContains(self.client.get(self.url), event.title)
        CommunityEvent.objects.update(moderation_status="approved", scheduled_at=timezone.now()-timedelta(days=1))
        self.assertEqual(list(self.client.get(self.url).context["past_events"]), [event])
        CommunityEvent.objects.update(removed_at=timezone.now())
        self.assertNotContains(self.client.get(self.url), event.title)

    def test_staff_membership_does_not_grant_control(self):
        admin = User.objects.create_superuser(username="admin")
        CommunityMembership.objects.create(community=self.row, user=admin)
        CommunityMembership.objects.filter(user=admin).update(joined_at=timezone.now()-timedelta(days=2))
        self.assertContains(self.client.get(self.url), "Create event")
        event = self.create()
        self.client.force_login(admin)
        self.assertNotContains(self.client.get(self.url), "Create event")
        self.assertEqual(self.client.post(self.url, self.data).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(action="cancel_event", event_id=event.pk,
                         revision=event.updated_at.isoformat())).status_code, 403)

    def test_leave_and_rejoin_releases_control_without_losing_events(self):
        event = self.create()
        cancel = dict(action="cancel_event", event_id=event.pk, revision=event.updated_at.isoformat())
        self.client.post(self.url, {"action": "leave"})
        self.client.post(self.url, {"action": "join"})
        self.assertEqual(self.client.post(self.url, cancel).status_code, 403)
        self.assertEqual(self.client.post(self.url, {**self.data, "title": "New"}).status_code, 403)
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(self.url), "Create event")
        self.assertTrue(self.client.get(self.url).context["can_claim"])
        self.assertEqual(self.client.post(self.url, {**self.data, "action":"claim", "title":"Fresh start",
                         "agree":"on", "welcome":"Welcome to the workshop!"}).status_code, 302)
        self.assertEqual(self.client.post(self.url, cancel).status_code, 302)
        event.refresh_from_db()
        self.assertEqual(event.organizer, self.leader)
        self.assertEqual(event.event_status, "cancelled")
        self.assertFalse(self.reader.is_staff)
        self.assertFalse(self.reader.has_perm("games.add_communityevent"))

    def test_other_game_and_forged_role(self):
        other = Game.objects.create(title="Another", release_year=2025)
        row = Community.objects.create(game=other, name="Another", slug="another")
        for user in (self.reader, self.leader):
            CommunityMembership.objects.create(community=row, user=user)
        url = reverse("game_group", args=[other.pk])
        self.assertNotContains(self.client.get(url), "Create event")
        self.assertEqual(self.client.post(url, {**self.data, "is_leader": "1",
                         "user_id": self.reader.pk, "game_id": self.game.pk}).status_code, 403)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(url, {**self.data, "action":"claim", "agree":"on",
                         "welcome":"Welcome to this group"}).status_code, 302)
        self.assertEqual(CommunityEvent.objects.get().game, other)

    def test_inactive_and_tied_memberships(self):
        CommunityMembership.objects.update(joined_at=timezone.now())
        self.assertTrue(self.client.get(self.url).context["is_leader"])
        self.leader.is_active = False
        self.leader.save(update_fields=["is_active"])
        self.client.force_login(self.reader)
        self.assertTrue(self.client.get(self.url).context["can_claim"])

    def test_first_join_and_csrf(self):
        game = Game.objects.create(title="Fresh", release_year=2024)
        url = reverse("game_group", args=[game.pk])
        self.assertNotContains(self.client.get(url), "Create event")
        self.assertEqual(self.client.post(url, {"action": "join"}).status_code, 302)
        self.assertTrue(self.client.get(url).context["can_claim"])
        guarded = Client(enforce_csrf_checks=True, HTTP_HOST="localhost")
        guarded.force_login(self.leader)
        self.assertEqual(guarded.post(url, self.data).status_code, 403)
        self.assertFalse(CommunityEvent.objects.exists())
