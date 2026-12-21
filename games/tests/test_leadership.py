from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth.models import User
from django.db import IntegrityError, close_old_connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from games.community_models import LeadershipNotice
from games.models import Community, CommunityEvent, CommunityMembership as Member, CommunityPost, Game
from games.services.community_actions import StaleSubmission, write_community
from games.services.group_events import change_event
from games.services.leadership import DAY, SOFIA, Role


def group(n, *players):
    game = Game.objects.create(title=f"Garden {n}", release_year=2025)
    row = Community.objects.create(game=game, slug=f"garden-{n}", name=game.title)
    for player in players:
        Member.objects.create(community=row, user=player)
    return row


def activity():
    day = timezone.now().astimezone(SOFIA) + 10*DAY
    return dict(action="claim", kind="challenge", title="First round", category="strategy",
                scheduled_at=day.strftime("%Y-%m-%dT15:00"), supervision="facilitated_demo",
                age_category="all_ages", description="Share your strategies.", agree="on",
                welcome="Welcome to the group!", challenge_goal="Win with the basic deck")


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class LeadershipTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.first = User.objects.create_user(username="one")
        self.second = User.objects.create_user(username="two")
        self.row = group(1, self.first, self.second)
        self.url = reverse("game_group", args=[self.row.game_id])
        self.client.force_login(self.second)
        self.member = Member.objects.get(user=self.second)

    def send(self, **values):
        return self.client.post(self.url, {**activity(), **values})

    def start(self):
        self.assertEqual(self.send().status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual(self.member.role, Role.INTERIM)

    def test_short_trial_without_auto_publishing(self):
        self.row.welcome = "Existing welcome"
        self.row.save()
        self.assertContains(self.client.get(self.url), "Start trial")
        self.assertEqual(self.client.post(self.url, {"action":"start_trial"}).status_code, 302)
        self.member.refresh_from_db()
        self.row.refresh_from_db()
        self.assertEqual(self.member.role, Role.INTERIM)
        page = self.client.get(self.url)
        self.assertContains(page, "Trial Leader")
        self.assertNotContains(page, "Interim Leader")
        self.assertEqual(self.member.active_days, [])
        self.assertEqual(self.row.welcome, "Existing welcome")
        self.assertFalse(CommunityEvent.objects.exists())
        self.assertFalse(CommunityPost.objects.exists())
        self.client.force_login(self.first)
        self.assertEqual(self.client.post(self.url, {"action":"start_trial"}).status_code, 409)
        self.client.force_login(self.second)
        self.assertEqual(self.send(action="create_event").status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual(len(self.member.active_days), 1)

    def test_opt_in_atomic_validation(self):
        self.assertTrue(self.client.get(self.url).context["can_claim"])
        for bad in [dict(welcome=""), dict(agree=""), dict(challenge_goal=""),
                    dict(challenge_goal="https://example.com"), dict(scheduled_at="2000-01-01T10:00")]:
            self.assertEqual(self.send(**bad).status_code, 400)
        self.assertFalse(CommunityEvent.objects.exists())
        self.assertFalse(Member.objects.exclude(role="member").exists())
        self.row.refresh_from_db()
        self.assertFalse(self.row.welcome)
        self.start()
        self.assertEqual(CommunityEvent.objects.get().challenge_goal, activity()["challenge_goal"])
        self.assertContains(self.client.get(self.url), "Leadership progress")
        self.client.force_login(self.first)
        self.assertEqual(self.send(title="Other").status_code, 409)
        self.assertEqual(CommunityEvent.objects.count(), 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Member.objects.filter(user=self.first).update(role="leader", role_assigned_at=timezone.now(),
                                                          last_leader_activity_at=timezone.now())

    def test_duplicate_activity_rolls_back_role_and_welcome(self):
        self.start()
        self.send(action="resign")
        self.client.force_login(self.first)
        self.assertEqual(self.send(welcome="This must be rolled back").status_code, 400)
        self.row.refresh_from_db()
        self.assertEqual(self.row.welcome, activity()["welcome"])
        self.assertFalse(Member.objects.exclude(role="member").exists())

    def test_resignation_and_limit(self):
        self.start()
        for i in range(2, 5):
            row = group(i, self.second)
            url = reverse("game_group", args=[row.game_id])
            self.assertEqual(self.client.post(url, activity()).status_code, 409 if i == 4 else 302)
        self.assertContains(self.client.get(url), "You lead 3")
        self.assertEqual(self.send(action="resign").status_code, 302)
        self.assertTrue(self.client.get(self.url).context["member"])
        self.assertEqual(self.client.post(url, activity()).status_code, 302)
        self.assertEqual(CommunityEvent.objects.count(), 4)

    def test_promotion_requires_all_three_conditions(self):
        self.start()
        now = timezone.now()
        def role():
            self.client.get(self.url)
            self.member.refresh_from_db()
            return self.member.role
        Member.objects.filter(pk=self.member.pk).update(role_assigned_at=now-8*DAY, active_days=["1","2","3"])
        self.assertEqual(role(), Role.INTERIM)
        for i in range(8):
            Member.objects.create(community=self.row, user=User.objects.create_user(username=f"user{i}"))
        Member.objects.filter(pk=self.member.pk).update(role_assigned_at=now-6*DAY)
        self.assertEqual(role(), Role.INTERIM)
        Member.objects.filter(pk=self.member.pk).update(role_assigned_at=now-8*DAY, active_days=["1","2"])
        self.assertEqual(role(), Role.INTERIM)
        self.send(action="post", content="Best opening?", title="Tips", category="tips")
        self.assertEqual(role(), Role.LEADER)
        self.assertEqual(self.send(action="rules", welcome="Help new players.").status_code, 302)
        self.assertContains(self.client.get(self.url), "Help new players.")

    def test_inactivity_warning_and_hold_survive_rejoin(self):
        self.start()
        for role, days in [(Role.INTERIM, 7), (Role.LEADER, 14)]:
            now = timezone.now()
            Member.objects.filter(user=self.second).update(role=role, role_assigned_at=now-20*DAY,
                                                          last_leader_activity_at=now-(days-1)*DAY)
            self.assertTrue(self.client.get(self.url).context["warning"])
            Member.objects.filter(user=self.second).update(last_leader_activity_at=now-days*DAY-timedelta(minutes=1))
            self.assertEqual(self.send(action="create_event", title="Late").status_code, 403)
            self.assertContains(self.client.get(reverse("game_groups")), "Leadership released")
            self.send(action="leave")
            self.send(action="join")
            self.assertEqual(self.send(title="Retry").status_code, 409)
            self.client.force_login(self.first)
            self.assertTrue(self.client.get(self.url).context["can_claim"])
            self.client.force_login(self.second)
            LeadershipNotice.objects.update(retry_at=now-DAY)
            self.assertTrue(self.client.get(self.url).context["can_claim"])

    def test_permissions_revision_and_activity(self):
        self.start()
        post = CommunityPost.objects.create(community=self.row, game=self.row.game, author=self.first,
            title="Starter", content="Content", moderation_status="approved", category="tips")
        def act(action):
            return self.send(action=action, post_id=post.pk, revision=post.updated_at.isoformat())
        self.assertEqual(self.send(action="rules").status_code, 403)
        self.assertEqual(act("pin").status_code, 302)
        self.assertEqual(act("unpin").status_code, 409)
        post.refresh_from_db()
        self.assertTrue(post.pinned)
        self.assertEqual(act("unpin").status_code, 302)
        post.refresh_from_db()
        self.send(action="comment", post_id=post.pk, content="Another tip")
        self.member.refresh_from_db()
        self.assertEqual(len(self.member.active_days), 1)
        self.assertEqual(act("hide_spam").status_code, 302)
        post.refresh_from_db()
        self.assertEqual(post.moderation_status, "rejected")

    def test_local_report_decisions(self):
        self.start()
        post = CommunityPost.objects.create(community=self.row, game=self.row.game, author=self.first,
            title="Starter", content="Content", moderation_status="approved", category="tips")
        self.send(action="report", post_id=post.pk, category="spam")
        data = dict(action="dismiss", post_id=post.pk, revision=post.updated_at.isoformat())
        self.assertEqual(self.send(**data).status_code, 403)
        Member.objects.filter(pk=self.member.pk).update(role=Role.LEADER)
        self.assertContains(self.client.get(self.url), "Dismiss reports")
        self.assertEqual(self.send(**data).status_code, 302)


class LeadershipConcurrencyTests(TransactionTestCase):
    def test_simultaneous_claim(self):
        users = [User.objects.create_user(username=f"user{i}") for i in range(2)]
        row = group(1, *users)
        game = row.game
        barrier = Barrier(2)
        def run(user):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                write_community(lambda: change_event(row, game, user, {**activity(), "title":user.username}))
                return True
            except StaleSubmission:
                return False
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run, users)), 1)
        self.assertEqual(CommunityEvent.objects.count(), 1)
        self.assertEqual(Member.objects.get(role=Role.INTERIM).user_id, CommunityEvent.objects.get().organizer_id)
