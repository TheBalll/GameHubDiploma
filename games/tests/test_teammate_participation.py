from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import close_old_connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from games.community_models import Community, Moderation
from games.services.teammate_actions import active_positions, create_listing, submit_request
from games.teammate_models import ParticipationState, TeamListing

from .test_teammate_foundation import approve_listing, game, make_draft, setup_demo


LOCAL = {"HTTP_HOST": "localhost"}


def action(entry, selected):
    return reverse("teammates:participation_action", args=[entry.team_id, entry.pk, selected])


def approve_support_listing(owner, community=None):
    draft = replace(make_draft(game("Participation Demo Game")), community_id=community.pk if community else None)
    team = create_listing(owner, draft, {"support": 1}, uuid4())
    approve_listing(team)
    return team


class TeammateParticipationTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="private-demo-organizer")
        self.player = User.objects.create_user(username="private-demo-player")
        self.second = User.objects.create_user(username="private-demo-second")
        self.outside = User.objects.create_superuser(username="outside-demo")
        setup_demo(self, self.owner, self.player, self.second)
        self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        self.community = Community.objects.create(name="Co-op topic", slug="coop", city_theme="Demo", country_code="BG")
        self.team = approve_support_listing(self.owner, self.community)
        self.details = reverse("teammates:detail", args=[self.team.pk])
        self.request_url = reverse("teammates:request_role", args=[self.team.pk])
        self.my_teams = reverse("teammates:my_teams")
        self.client.force_login(self.player)

    def role_payload(self, **changes):
        return {"role": "support", "revision": self.team.updated_at.isoformat(), "submission_id": uuid4(), **changes}

    def submit(self, user=None):
        return submit_request(user or self.player, self.team.pk, "support", uuid4(), self.team.updated_at)

    def test_request_replay_duplicate_and_withdraw_are_consistent(self):
        self.assertContains(self.client.get(self.details, **LOCAL), "Support · 1 open")
        payload = self.role_payload()
        response = self.client.post(self.request_url, payload, follow=True, **LOCAL)
        self.assertContains(response, "Waiting for a reply")
        self.assertContains(response, "Withdraw request")
        self.assertRedirects(self.client.post(self.request_url, payload, **LOCAL), self.my_teams, fetch_redirect_response=False)
        self.assertContains(self.client.post(self.request_url, self.role_payload(), **LOCAL), "already have a request", status_code=400)
        entry = self.team.participations.get()
        self.assertIsNone(entry.position_id)
        self.assertEqual(active_positions(self.team).filter(occupied=False).count(), 1)
        withdrawn = self.client.post(action(entry, "withdraw"), follow=True, **LOCAL)
        self.assertContains(withdrawn, "Request cancelled")
        self.assertNotContains(withdrawn, "Withdraw request")
        self.assertContains(self.client.post(self.request_url, payload, follow=True, **LOCAL), "already has a result")
        self.assertEqual(self.team.participations.count(), 1)

    def test_accept_full_decline_and_leave_update_each_view(self):
        own, other = self.submit(), self.submit(self.second)
        details = self.client.get(self.details, **LOCAL)
        self.assertNotContains(details, "Demo Player 3")
        self.client.force_login(self.owner)
        listing = self.client.get(reverse("teammates:my_listings"), **LOCAL)
        self.assertContains(listing, "2 waiting requests")
        initial = self.client.get(self.details, **LOCAL)
        self.assertContains(initial, "Demo Player 2")
        self.assertNotContains(initial, self.player.username)
        self.assertEqual(self.client.post(action(own, "accept"), **LOCAL).status_code, 302)
        full = self.client.get(self.details, **LOCAL)
        self.assertContains(full, "Team full")
        self.assertContains(full, "This role is full")
        self.assertNotContains(full, action(other, "accept"))
        self.assertContains(self.client.post(action(other, "accept"), **LOCAL), "last place", status_code=409)
        self.assertEqual(self.client.post(action(other, "reject"), **LOCAL).status_code, 302)
        self.client.force_login(self.second)
        self.assertContains(self.client.get(self.my_teams, {"status": "history"}, **LOCAL), "Request declined")
        self.assertNotContains(self.client.get(self.details, **LOCAL), "Request to join")
        self.client.force_login(self.player)
        active = self.client.get(self.my_teams, {"status": "active"}, **LOCAL)
        self.assertContains(active, "Your place is confirmed")
        self.assertContains(active, "Confirm leave")
        self.assertContains(self.client.post(action(own, "leave"), follow=True, **LOCAL), "Left team")
        self.assertContains(self.client.get(self.details, **LOCAL), "Support · 1 open")
        self.assertFalse(active_positions(self.team).filter(occupied=True).exists())

    def test_actions_require_csrf_correct_account_and_matching_objects(self):
        entry = self.submit(self.second)
        self.assertEqual(self.client.get(self.request_url, **LOCAL).status_code, 405)
        self.assertEqual(self.client.get(action(entry, "withdraw"), **LOCAL).status_code, 405)
        self.assertEqual(self.client.post(action(entry, "withdraw"), **LOCAL).status_code, 404)
        self.assertEqual(self.client.post(action(entry, "accept"), **LOCAL).status_code, 404)
        self.client.force_login(self.outside)
        self.assertEqual(self.client.post(self.request_url, self.role_payload(), **LOCAL).status_code, 404)
        self.assertEqual(self.client.get(self.my_teams, **LOCAL).status_code, 404)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.owner)
        self.assertEqual(csrf.post(action(entry, "accept"), **LOCAL).status_code, 403)
        self.client.force_login(self.owner)
        mismatched = reverse("teammates:participation_action", args=[self.team.pk + 1, entry.pk, "reject"])
        self.assertEqual(self.client.post(mismatched, **LOCAL).status_code, 404)
        entry.refresh_from_db()
        self.assertEqual(entry.status, ParticipationState.PENDING)

    def test_stale_forms_and_inactive_community_cannot_assign_a_place(self):
        payload = self.role_payload()
        entry = self.submit(self.second)
        approve_listing(self.team)
        self.assertContains(self.client.post(self.request_url, payload, **LOCAL), "listing has changed", status_code=409)
        self.community.is_active = False
        self.community.save(update_fields=["is_active"])
        response = self.client.post(self.request_url, self.role_payload(), **LOCAL)
        self.assertContains(response, "Browse open teams", status_code=404)
        self.assertIn("no-store", response["Cache-Control"])
        self.client.force_login(self.owner)
        self.assertContains(self.client.post(action(entry, "accept"), **LOCAL), "can no longer be accepted", status_code=400)
        self.assertFalse(active_positions(self.team).filter(occupied=True).exists())

    def test_private_revised_text_is_hidden_but_member_can_still_leave(self):
        entry = self.submit()
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(action(entry, "accept"), **LOCAL).status_code, 302)
        TeamListing.objects.filter(pk=self.team.pk).update(title="Unapproved revised title", moderation_status=Moderation.PENDING)
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(self.details, **LOCAL).status_code, 404)
        page = self.client.get(self.my_teams, **LOCAL)
        self.assertContains(page, "Listing unavailable")
        self.assertNotContains(page, "Unapproved revised title")
        self.assertContains(self.client.post(action(entry, "leave"), follow=True, **LOCAL), "Left team")


class TeammateParticipationRaceTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="demo-organizer")
        self.first = User.objects.create_user(username="demo-first")
        self.second = User.objects.create_user(username="demo-second")
        setup_demo(self, self.owner, self.first, self.second)
        self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        self.team = approve_support_listing(self.owner)
        self.first_request, self.second_request = [
            submit_request(user, self.team.pk, "support", uuid4(), self.team.updated_at) for user in (self.first, self.second)
        ]

    def concurrent_posts(self, *requests):
        clients = [Client() for _ in requests]
        for client, (user, _) in zip(clients, requests):
            client.force_login(user)
        barrier = Barrier(len(requests))

        def post(client, url):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                return client.post(url, **LOCAL).status_code
            finally:
                close_old_connections()

        with ThreadPoolExecutor(len(requests)) as pool:
            jobs = [pool.submit(post, client, url) for client, (_, url) in zip(clients, requests)]
            return [job.result(timeout=12) for job in jobs]

    def test_concurrent_http_approvals_assign_last_place_once(self):
        responses = self.concurrent_posts((self.owner, action(self.first_request, "accept")),
                                          (self.owner, action(self.second_request, "accept")))
        self.assertCountEqual(responses, [302, 409])
        self.assertEqual(self.team.participations.filter(status=ParticipationState.ACCEPTED).count(), 1)
        self.assertEqual(self.team.participations.filter(status=ParticipationState.PENDING).count(), 1)
        self.assertEqual(active_positions(self.team).filter(occupied=True).count(), 1)

    def test_concurrent_http_withdraw_and_approve_cannot_both_succeed(self):
        responses = self.concurrent_posts((self.first, action(self.first_request, "withdraw")),
                                          (self.owner, action(self.first_request, "accept")))
        self.assertCountEqual(responses, [302, 409])
        self.first_request.refresh_from_db()
        self.assertIn(self.first_request.status, (ParticipationState.CANCELLED, ParticipationState.ACCEPTED))
        self.assertEqual(bool(self.first_request.position_id), self.first_request.status == ParticipationState.ACCEPTED)
