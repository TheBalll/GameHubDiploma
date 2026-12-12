from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from games.services.teammate_actions import change_listing_state, change_participation, create_listing, edit_listing, submit_request
from games.teammate_models import ListingState, ParticipationState
from games.teammate_options import ROLES

from .test_teammate_foundation import approve_listing, game, make_draft, setup_demo


class TeamCompositionTests(TestCase):
    def setUp(self):
        self.owner, self.player, self.other = [User.objects.create_user(username=f"demo-{i}") for i in range(3)]
        setup_demo(self, self.owner, self.player, self.other)
        self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        self.draft = replace(make_draft(game()), owner_role="support")
        self.team = create_listing(self.owner, self.draft, {"support": 2, "builder": 1}, uuid4())
        approve_listing(self.team)
        self.url = reverse("teammates:detail", args=[self.team.pk])
        self.client.force_login(self.player)

    def get(self, url=None, **params):
        return self.client.get(url or self.url, params, HTTP_HOST="localhost")

    def request(self, player, role):
        return submit_request(player, self.team.pk, role, uuid4(), self.team.updated_at)

    def test_role_shared_with_organizer_and_pending_requests(self):
        self.request(self.player, "support")
        self.request(self.other, "support")
        page = self.get()
        self.assertContains(page, 'data-team-role="support"', count=1)
        self.assertContains(page, 'data-place="organizer"', count=1)
        self.assertContains(page, 'data-place="empty"', count=3)
        self.assertContains(page, "25% filled")
        self.assertContains(page, ROLES["support"][1])
        self.assertContains(page, "Waiting requests do not reserve places")
        self.assertNotContains(page, 'data-choose-role=')
        self.assertContains(self.get(reverse("teammates:my_teams")), "1 of 4 filled")
        self.client.force_login(self.owner)
        self.assertContains(self.get(reverse("teammates:my_listings")), "1 of 4 filled")

    def test_approval_and_leave_update_role_and_overall_counts(self):
        entry = self.request(self.other, "builder")
        change_participation(self.owner, self.team.pk, entry.pk, ParticipationState.ACCEPTED)
        page = self.get()
        self.assertContains(page, "50% filled")
        self.assertContains(page, 'data-place="occupied"', count=1)
        self.assertNotContains(page, 'data-choose-role="builder"')
        self.assertContains(page, 'data-choose-role="support"')
        self.assertContains(self.get(reverse("teammates:discover")), "Support × 2")
        change_participation(self.other, self.team.pk, entry.pk, ParticipationState.LEFT)
        self.assertContains(self.get(), 'data-choose-role="builder"')

    def test_waiting_player_sees_when_the_role_is_taken_and_released(self):
        self.request(self.player, "builder")
        entry = self.request(self.other, "builder")
        change_participation(self.owner, self.team.pk, entry.pk, ParticipationState.ACCEPTED)
        for page in (self.get(), self.get(reverse("teammates:my_teams"))):
            self.assertContains(page, "This role is full right now")
            self.assertContains(page, "Withdraw request")
            self.assertContains(page, "2 open places")
        change_participation(self.other, self.team.pk, entry.pk, ParticipationState.LEFT)
        self.assertNotContains(self.get(), "This role is full right now")

    def test_edit_excludes_retired_places_and_stops_recruitment_until_review(self):
        self.client.force_login(self.owner)
        revised = edit_listing(self.owner, self.team.pk, self.draft, {"explorer": 1}, self.team.updated_at)
        page = self.get()
        self.assertContains(page, "1 of 2 filled")
        self.assertContains(page, "Unfilled · On hold")
        self.assertNotContains(page, 'data-team-role="builder"')
        self.assertNotContains(page, "1 open place")
        approve_listing(revised)
        change_listing_state(self.owner, revised.pk, ListingState.CLOSED, revised.updated_at)
        self.assertContains(self.get(), "Requests paused")

    def test_my_teams_uses_batched_positions_for_visible_listings(self):
        def queries(count):
            with CaptureQueriesContext(connection) as captured:
                result = self.get(reverse("teammates:my_teams"))
            self.assertContains(result, "1 of 4 filled", count=count)
            self.assertEqual(sum('FROM "games_teamposition"' in row["sql"] for row in captured), 1)
            return len(captured)

        self.request(self.player, "builder")
        single = queries(1)
        for _ in range(3):
            self.team = create_listing(self.owner, self.draft, {"builder": 3}, uuid4())
            approve_listing(self.team)
            self.request(self.player, "builder")
        self.assertEqual(queries(4), single)
