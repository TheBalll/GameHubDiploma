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
        self.staff = User.objects.create_superuser(username="host")
        self.reader = User.objects.create_user(username="player")
        self.client.force_login(self.staff)
        self.game = Game.objects.create(title="Example", release_year=2024)
        self.row = Community.objects.create(game=self.game, name="Example", slug="first")
        for user in (self.staff, self.reader):
            CommunityMembership.objects.create(community=self.row, user=user)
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
        self.client.force_login(self.staff)
        self.row.communitymembership_set.filter(user=self.staff).delete()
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
        CommunityMembership.objects.create(community=row, user=self.staff)
        url = reverse("game_group", args=[other.pk])
        self.assertNotContains(self.client.get(url), event.title)
        self.assertEqual(self.client.post(url, cancel).status_code, 404)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(self.url, cancel).status_code, 403)
        self.client.force_login(self.staff)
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
