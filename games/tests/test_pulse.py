from datetime import timedelta

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from games.community_models import (ActivityPreference, ActivityRecap, Community, CommunityEvent,
                                    CommunityMembership, PulseDecision, PulseVote)
from games.models import Game
from games.services.leadership import SOFIA


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class PulseTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.people = [User.objects.create_user(username=f"user{i}") for i in range(4)]
        self.game = Game.objects.create(title="Summit", release_year=2026)
        self.row = Community.objects.create(game=self.game, name="Summit", slug="summit")
        self.url = reverse("game_group", args=[self.game.pk])
        self.pref = reverse("event_preferences")
        self.index = reverse("game_groups") + "?scope=activities"
        for i, person in enumerate(self.people[:3]):
            CommunityMembership.objects.create(community=self.row, user=person,
                role="leader" if i == 0 else "member", role_assigned_at=timezone.now() if not i else None,
                last_leader_activity_at=timezone.now() if not i else None)
        self.when = timezone.now() + timedelta(days=5)
        self.client.force_login(self.people[0])

    def send(self, index, action="pulse_vote", idea="workshop", **extra):
        user = self.people[index]
        self.client.force_login(user)
        data = {"action": action, "round": 1, "idea": idea, "owner": user.pk,
                "scheduled_at": self.when.astimezone(SOFIA).strftime("%Y-%m-%dT%H:%M")}
        return self.client.post(self.url, {**data, **extra})

    def event(self, **values):
        return CommunityEvent.objects.create(
            game=self.game, community=self.row, organizer=self.people[0], title="Practice",
            category="video", age_category="all_ages", description="Learn together",
            moderation_status="approved", **{"scheduled_at": self.when, "supervision": "moderated_online", **values},
        )

    def test_vote_switch_withdraw_and_leave(self):
        for idea in ("workshop", "workshop", "challenge"):
            self.assertEqual(self.send(1, idea=idea).status_code, 302)
        self.assertEqual(PulseVote.objects.get().idea, "challenge")
        self.send(1, idea="withdraw")
        self.assertFalse(PulseVote.objects.exists())
        self.send(1)
        self.client.post(self.url, {"action": "leave"})
        self.assertFalse(PulseVote.objects.exists())

    def test_scope_and_csrf(self):
        self.assertEqual(self.send(3).status_code, 403)
        self.assertEqual(self.send(1, owner=self.people[0].pk).status_code, 403)
        self.send(1, idea="fake")
        secure = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        secure.force_login(self.people[0])
        self.assertEqual(secure.post(self.url, {"action": "pulse_vote"}).status_code, 403)
        self.assertFalse(PulseVote.objects.exists())

    def test_threshold_recheck_and_retry(self):
        for i in range(3):
            self.send(i)
        self.assertEqual(self.send(1, "pulse_publish").status_code, 403)
        self.send(1, idea="discussion")
        self.send(0, "pulse_publish")
        self.assertFalse(CommunityEvent.objects.exists())
        self.send(1)
        self.send(0, "pulse_publish", city="burgas")
        self.assertFalse(CommunityEvent.objects.exists())
        for _ in range(2):
            self.send(0, "pulse_publish", city="burgas", venue_type="library")
        self.assertEqual(CommunityEvent.objects.count(), 1)
        self.assertEqual(PulseDecision.objects.get().votes, 3)
        self.assertEqual(CommunityEvent.objects.get().city, "burgas")
        self.send(1)
        self.assertFalse(PulseVote.objects.exists())
        self.assertContains(self.client.get(self.url), "Pulse pick")

    def test_challenge(self):
        for i in range(3):
            self.send(i, idea="challenge")
        self.send(0, "pulse_publish", "challenge")
        self.assertTrue(CommunityEvent.objects.get().challenge_goal)

    def test_private_preferences_and_schedule(self):
        online = self.event()
        local = self.event(city="burgas", venue_type="library", supervision="facilitated_demo")
        self.client.post(self.url, {"action":"join_activity", "event_id":online.pk,
                                    "revision":online.updated_at.isoformat()})
        data = {"owner": self.people[0].pk, "city":"burgas", "in_person":"on"}
        self.assertEqual(self.client.post(self.pref, data).status_code, 302)
        self.client.logout()
        self.client.force_login(self.people[0])
        self.assertEqual([e.pk for e in self.client.get(reverse("home")).context["social"]["events"]], [local.pk])
        self.assertEqual([e.pk for e in self.client.get(self.index+"&joined=1").context["activities"]], [online.pk])
        self.assertEqual([e.pk for e in self.client.get(self.index+"&format=online").context["activities"]], [online.pk])
        self.client.force_login(self.people[1])
        self.assertEqual(self.client.post(self.pref, data).status_code, 403)
        self.assertEqual(self.client.get(self.pref).context["form"].instance.city, "")
        self.assertNotContains(self.client.get(reverse("public_profile",args=[self.people[0].pk])), "Burgas")

    def test_invalid_preferences(self):
        for fields in ({"city":"sofia"}, {"city":"unknown", "online":"on"}):
            self.client.post(self.pref, {"owner": self.people[0].pk, **fields})
        self.assertFalse(ActivityPreference.objects.exists())

    def test_recap_rules(self):
        event = self.event()
        self.assertEqual(self.send(0,"start_recap",event_id=event.pk).status_code, 404)
        event.scheduled_at = timezone.now() - timedelta(days=1)
        event.event_status = "cancelled"
        event.save()
        self.assertEqual(self.send(0,"start_recap",event_id=event.pk).status_code, 404)
        event.event_status = "completed"
        event.save()
        for invalid in ("   ", "a"*601, "https://example.com"):
            self.send(0, "start_recap", event_id=event.pk, summary=invalid)
            self.assertFalse(ActivityRecap.objects.exists())
        for i, summary in enumerate(("We tried two strategies.", "Overwrite")):
            self.assertEqual(self.send(i, "start_recap", event_id=event.pk, summary=summary).status_code, 302)
        page = self.client.get(self.url)
        self.assertContains(page, "We tried two strategies.")
        self.assertContains(page, "Learn together")
        self.assertEqual(ActivityRecap.objects.get().discussion.content, "We tried two strategies.")
        self.assertEqual(ActivityRecap.objects.count(),1)
        self.assertContains(self.client.get(self.url), "Open recap")
        thread = ActivityRecap.objects.get().discussion
        thread.removed_at = timezone.now()
        thread.save()
        self.assertNotContains(self.client.get(self.url), "Open recap")
        self.assertEqual(self.send(1,"start_recap",event_id=event.pk).status_code, 404)
