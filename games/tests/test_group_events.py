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

    def test_example_venue_and_city_search(self):
        self.data.update(city="burgas", venue_type="library", compact="1", kind="event")
        self.data.pop("supervision")
        event = self.create()
        self.assertEqual(event.supervision, "facilitated_demo")
        index = reverse("game_groups") + "?scope=activities"
        self.assertContains(self.client.get(index + "&city=burgas"), "Burgas · Public library")
        self.assertNotContains(self.client.get(index + "&city=varna"), event.title)
        self.assertContains(self.client.get(reverse("home")), "Burgas · Public library")

    def test_reject_partial_or_invalid_venues(self):
        for extra in ({"city": "burgas"}, {"venue_type": "library"},
                      {"city": "unlisted", "venue_type": "expo"},
                      {"city": "burgas", "venue_type": "expo", "kind": "challenge", "challenge_goal": "Win"}):
            self.client.post(self.url, {**self.data, **extra})
            self.assertFalse(CommunityEvent.objects.exists())

    def test_compact_activity(self):
        data = dict(action="create_event", compact="1", kind="challenge",
                    scheduled_at=self.data["scheduled_at"], title="Basic tools", description="Solve a puzzle")
        self.assertEqual(self.client.post(self.url, {**data, "description": "x"*201}).status_code, 400)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        event = CommunityEvent.objects.get()
        self.assertEqual(event.challenge_goal, "Solve a puzzle")
        self.assertEqual((event.category, event.age_category, event.supervision),
                         ("video", "all_ages", "moderated_online"))
        self.assertContains(self.client.get(self.url), "Solve a puzzle", count=1)
        data.update(kind="event", category="strategy", title="Game night")
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(CommunityEvent.objects.get(title="Game night").challenge_goal, "")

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
        self.assertNotContains(page, "Create activity")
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
        self.assertContains(self.client.get(self.url), "Create activity")
        event = self.create()
        self.client.force_login(admin)
        self.assertNotContains(self.client.get(self.url), "Create activity")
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
        self.assertNotContains(self.client.get(self.url), "Create activity")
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
        self.assertNotContains(self.client.get(url), "Create activity")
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
        self.assertNotContains(self.client.get(url), "Create activity")
        self.assertEqual(self.client.post(url, {"action": "join"}).status_code, 302)
        self.assertTrue(self.client.get(url).context["can_claim"])
        guarded = Client(enforce_csrf_checks=True, HTTP_HOST="localhost")
        guarded.force_login(self.leader)
        self.assertEqual(guarded.post(url, self.data).status_code, 403)
        self.assertFalse(CommunityEvent.objects.exists())

@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class ActivityIndexTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.user = User.objects.create_user(username="visitor")
        self.client.force_login(self.user)
        self.game = Game.objects.create(title="Garden", release_year=2025)
        self.group = Community.objects.create(game=self.game, name="Garden", slug="garden")
        self.index = reverse("game_groups") + "?scope=activities"
        self.event = CommunityEvent.objects.create(community=self.group, game=self.game,
            organizer=self.user, scheduled_at=timezone.now()+timedelta(days=2),
            moderation_status="approved", title="Team puzzle", description="Solve a puzzle",
            category="strategy", age_category="all_ages", supervision="moderated_online")
        self.draft = reverse("game_group", args=[self.game.pk])+f"?discuss={self.event.pk}"

    def test_filters_and_drafts(self):
        self.assertContains(self.client.get(self.index+"&q=Garden&kind=event"), "Team puzzle")
        self.assertNotContains(self.client.get(self.index+"&mine=1"), "Team puzzle")
        self.assertNotContains(self.client.get(self.index+"&kind=challenge"), "Team puzzle")
        self.assertNotContains(self.client.get(self.draft), 'class="gh-compose" open')
        CommunityMembership.objects.create(community=self.group,user=self.user)
        self.assertContains(self.client.get(self.index+"&mine=1"), "Team puzzle")
        self.assertContains(self.client.get(self.draft), 'value="Team puzzle"')
        self.event.challenge_goal = "Win a round"
        self.event.save()
        self.assertContains(self.client.get(self.index+"&kind=challenge"), "Win a round")

    def test_unavailable(self):
        CommunityMembership.objects.create(community=self.group,user=self.user)
        for changes in ({"event_status":"cancelled"}, {"moderation_status":"pending"},
                        {"removed_at":timezone.now()}, {"scheduled_at":timezone.now()-timedelta(days=1)}):
            CommunityEvent.objects.filter(pk=self.event.pk).update(**changes)
            self.assertNotContains(self.client.get(self.index), "Team puzzle")
            self.assertNotContains(self.client.get(self.draft), 'class="gh-compose" open')
            self.event.save()
        self.group.is_active=False
        self.group.save()
        self.assertNotContains(self.client.get(self.index), "Team puzzle")
        self.client.logout()
        self.assertEqual(self.client.get(self.index).status_code,404)

    def test_choice_is_private_persistent_and_idempotent(self):
        from games.community_models import ActivityParticipation
        url = reverse("game_group", args=[self.game.pk])
        data = dict(action="join_activity", event_id=self.event.pk, revision=self.event.updated_at.isoformat())
        self.assertEqual(self.client.post(url, data).status_code, 403)
        member = CommunityMembership.objects.create(community=self.group, user=self.user)
        headers = {"HTTP_X_DISCUSSION_OWNER": str(self.user.pk)}
        self.assertEqual(self.client.post(url, data, HTTP_X_DISCUSSION_OWNER="0").status_code, 403)
        csrf = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(url, data, **headers).status_code, 403)
        for _ in range(2):
            self.assertEqual(self.client.post(url, data, **headers).json(), {"participating": True})
        self.assertEqual(ActivityParticipation.objects.count(), 1)
        schedule = self.index + "&joined=1"
        self.assertContains(self.client.get(schedule), "Team puzzle")
        self.assertNotContains(self.client.get(schedule + "&kind=challenge"), "Team puzzle")
        self.client.logout()
        self.client.force_login(self.user)
        for path in (self.index, url, reverse("home")):
            self.assertContains(self.client.get(path), 'value="leave_activity"')
        other = User.objects.create_user(username="other_member")
        CommunityMembership.objects.create(community=self.group, user=other)
        self.client.force_login(other)
        self.assertContains(self.client.get(schedule), "Your schedule is empty")
        self.assertNotContains(self.client.get(url), 'value="leave_activity"')
        self.client.force_login(self.user)
        for _ in range(2):
            self.assertFalse(self.client.post(url, {**data, "action":"leave_activity"}, **headers).json()["participating"])
        self.assertFalse(ActivityParticipation.objects.exists())
        self.client.post(url, data)
        member.delete()
        self.assertFalse(ActivityParticipation.objects.exists())

    def test_activity_validity_and_scope(self):
        url = reverse("game_group", args=[self.game.pk])
        CommunityMembership.objects.create(community=self.group, user=self.user)
        data = dict(action="join_activity", event_id=self.event.pk, revision=self.event.updated_at.isoformat())
        self.assertEqual(self.client.post(url, {**data, "revision":"old"}).status_code, 409)
        for changes, code in [({"event_status":"cancelled"},409), ({"moderation_status":"pending"},404),
                              ({"removed_at":timezone.now()},404), ({"game":None},404),
                              ({"scheduled_at":timezone.now()-timedelta(days=1)},409)]:
            CommunityEvent.objects.filter(pk=self.event.pk).update(**changes)
            self.assertEqual(self.client.post(url, data).status_code, code)
            self.event.save()
            data["revision"] = self.event.updated_at.isoformat()
