from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from games.community_models import Community, Moderation
from games.services.teammate_actions import change_participation, create_listing, submit_request
from games.teammate_models import ListingState, ParticipationState, TeamListing

from .test_catalog_identity import confirmed
from .test_teammate_foundation import approve_listing, game, make_draft, setup_demo


LOCAL = {"HTTP_HOST": "localhost"}


class TeammateEditorTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="teammate-owner")
        self.player = User.objects.create_user(username="teammate-player")
        self.game = game("Local Demo Game")
        setup_demo(self, self.owner, self.player)
        self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        self.client.force_login(self.owner)
        self.create = reverse("teammates:create")

    def test_game_preview_is_read_only_scoped_and_excludes_library_actions(self):
        url = reverse("teammates:game_preview", args=[self.game.pk])
        editor = self.client.get(self.create, **LOCAL)
        self.assertContains(editor, 'aria-controls="editor-game-dialog"')
        self.assertContains(editor, 'teammates-editor.js?v=presentation-readiness')
        self.assertContains(editor, 'teammates-game-picker.js?v=presentation-readiness')
        self.assertNotContains(editor, 'target="_blank"')
        preview = self.client.get(url, **LOCAL)
        self.assertContains(preview, f'data-game-preview="{self.game.pk}"')
        self.assertContains(preview, self.game.title)
        self.assertNotContains(preview, "addToLibraryForm")
        self.assertEqual(preview.context["navigation_scope"], editor.context["navigation_scope"])
        self.assertIn("no-store", preview["Cache-Control"])
        self.assertEqual(self.client.post(url, **LOCAL).status_code, 405)
        self.assertEqual(Client().get(url, **LOCAL).status_code, 404)

    def data(self, *, team=None, roles=(("support", 2),), **values):
        data = {
            "game_id": self.game.pk, "objective": "training", "title": "Editor test listing",
            "description": "Practice a new in-game route.", "mode": "co_op", "playstyle": "strategic",
            "owner_role": "strategist", "positions-TOTAL_FORMS": len(roles),
            "positions-INITIAL_FORMS": int(team is not None),
        }
        if team:
            data["revision"] = team.updated_at.isoformat()
        else:
            data["submission_id"] = uuid4()
        for index, (role, count) in enumerate(roles):
            data.update({f"positions-{index}-role": role, f"positions-{index}-count": count})
        return {**data, **values}

    def listing(self, *, approved=False, selected=None):
        draft = make_draft(selected or self.game)
        team = create_listing(self.owner, draft, {"support": 2}, uuid4())
        if approved:
            approve_listing(team)
        return team

    def test_create_moderates_and_a_replayed_submission_creates_one_listing(self):
        self.assertContains(self.client.get(self.create, **LOCAL), "Team Preview")
        data = self.data(roles=(("support", 2), ("tank", 1)))
        post = self.client.post(self.create, data, **LOCAL)
        team = TeamListing.objects.get()
        detail = reverse("teammates:detail", args=[team.pk])
        self.assertRedirects(post, detail, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(self.create, data, **LOCAL), detail, fetch_redirect_response=False)
        self.assertEqual(list(team.positions.order_by("number").values_list("role", flat=True)), ["support", "support", "tank"])
        self.assertEqual(team.moderation_status, Moderation.PENDING)
        self.assertContains(self.client.get(detail, **LOCAL), "Under review")
        self.assertContains(self.client.get(reverse("teammates:my_listings"), {"status": "review"}, **LOCAL), team.title)
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(detail, **LOCAL).status_code, 404)

    def test_invalid_inputs_keep_entered_values_and_never_create_a_listing(self):
        community = Community.objects.create(name="Former topic", slug="former", city_theme="Demo", country_code="BG", is_active=False)
        scenarios = (
            (self.data(roles=(("support", 2), ("support", 1))), "This role already has a row"),
            (self.data(roles=(("support", 11), ("tank", 1))), "Use at most 11 teammate places"),
            (self.data(description="Join at https://example.com"), "without links, contact details"),
            (self.data(game_id=999999), "Select a valid choice"),
            (self.data(community_id=community.pk), "Select a valid choice"),
            (self.data(roles=()), "Add at least one teammate role"),
        )
        for payload, message in scenarios:
            with self.subTest(message=message):
                response = self.client.post(self.create, payload, **LOCAL)
                self.assertContains(response, message, status_code=400)
                self.assertContains(response, "Editor test listing", status_code=400)
        self.assertFalse(TeamListing.objects.exists())

    def test_edit_cannot_reduce_occupied_roles_and_stale_changes_are_rejected(self):
        team = self.listing(approved=True)
        request = submit_request(self.player, team.pk, "support", uuid4(), team.updated_at)
        accepted = change_participation(self.owner, team.pk, request.pk, ParticipationState.ACCEPTED)
        edit = reverse("teammates:edit", args=[team.pk])
        old_data = self.data(team=team, roles=(("tank", 1),))
        self.assertContains(self.client.post(edit, old_data, **LOCAL), "roles already taken", status_code=400)
        team.refresh_from_db()
        self.assertEqual(team.moderation_status, Moderation.APPROVED)
        ok = self.data(team=team, roles=(("support", 1), ("tank", 2)))
        self.assertEqual(self.client.post(edit, ok, **LOCAL).status_code, 302)
        team.refresh_from_db()
        accepted.refresh_from_db()
        self.assertEqual(team.moderation_status, Moderation.PENDING)
        self.assertEqual(accepted.status, ParticipationState.ACCEPTED)
        self.assertIsNone(accepted.position.retired_at)
        stale = self.client.post(edit, ok, **LOCAL)
        self.assertContains(stale, "This listing has changed", status_code=409)

    def test_edit_preserves_a_locked_game_when_a_canonical_mapping_arrives_later(self):
        alias = game("Older Steam entry", steam_id=800)
        team = self.listing(approved=True, selected=alias)
        submit_request(self.player, team.pk, "support", uuid4(), team.updated_at)
        canonical = game("New canonical entry", igdb_id=900)
        confirmed(800, 900)
        edit = reverse("teammates:edit", args=[team.pk])
        self.assertContains(self.client.get(edit, **LOCAL), "This listing already has participation history")
        self.assertEqual(self.client.post(edit, self.data(team=team, game_id=canonical.pk), **LOCAL).status_code, 302)
        team.refresh_from_db()
        self.assertEqual(team.game_id, alias.pk)

    def test_lifecycle_actions_use_confirmation_csrf_and_owner_only_access(self):
        team = self.listing(approved=True)
        close = reverse("teammates:manage", args=[team.pk, "close"])
        reopen = reverse("teammates:manage", args=[team.pk, "reopen"])
        archive = reverse("teammates:manage", args=[team.pk, "archive"])
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.owner)
        self.assertContains(csrf.get(close, **LOCAL), "Waiting requests will be cancelled")
        self.assertEqual(csrf.post(close, {"revision": team.updated_at.isoformat()}, **LOCAL).status_code, 403)
        self.assertEqual(TeamListing.objects.get(pk=team.pk).lifecycle, ListingState.OPEN)
        token = csrf.cookies[settings.CSRF_COOKIE_NAME].value
        for url, expected in ((close, ListingState.CLOSED), (reopen, ListingState.OPEN), (archive, ListingState.ARCHIVED)):
            response = csrf.post(url, {"revision": team.updated_at.isoformat()}, HTTP_X_CSRFTOKEN=token, **LOCAL)
            self.assertEqual(response.status_code, 302)
            team.refresh_from_db()
            self.assertEqual(team.lifecycle, expected)
        edit = reverse("teammates:edit", args=[team.pk])
        self.assertEqual(self.client.get(edit, **LOCAL).status_code, 404)
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(edit, **LOCAL).status_code, 404)
        self.assertEqual(self.client.post(reopen, {"revision": team.updated_at}, **LOCAL).status_code, 404)
        self.assertNotContains(self.client.get(reverse("teammates:my_listings"), **LOCAL), team.title)

    def test_authoring_is_unavailable_outside_the_opted_in_demo(self):
        manifest = replace(settings.COMMUNITY_DEMO, teammates_enabled=False)
        with self.settings(COMMUNITY_DEMO=manifest):
            response = self.client.post(self.create, self.data(), **LOCAL)
            self.assertEqual(response.status_code, 404)
            self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(TeamListing.objects.exists())
