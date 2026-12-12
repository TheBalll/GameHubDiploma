from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from games.models import LibraryEntry
from games.services.teammate_actions import change_participation, create_listing, submit_request
from games.services.teammate_discovery import card_data, with_cards
from games.services.teammate_fit import WEIGHTS, criterion_state, fit_category, playstyle_fit
from games.teammate_forms import FitPreferences
from games.teammate_models import ParticipationState, TeamListing
from games.teammate_options import Playstyle

from .test_catalog_identity import confirmed
from .test_teammate_foundation import approve_listing, game, make_draft, setup_demo


class FitRuleTests(SimpleTestCase):
    def test_exact_thresholds_and_coverage(self):
        self.assertEqual(WEIGHTS, {"role": 35, "mode": 25, "playstyle": 20, "objective": 20})
        for matched, evaluated, count, label in [
            (0, 0, 0, "Not Enough Information"), (50, 50, 1, "Not Enough Information"),
            (49, 49, 2, "Not Enough Information"), (50, 50, 2, "Strong Fit"),
            (85, 100, 4, "Strong Fit"), (56, 66, 3, "Good Fit"), (60, 100, 4, "Good Fit"),
            (40, 67, 3, "Partial Fit"), (1, 55, 2, "Partial Fit"), (0, 55, 2, "No Fit"),
        ]:
            with self.subTest(matched=matched, evaluated=evaluated):
                self.assertEqual(fit_category(matched, evaluated, count), label)

    def test_only_canonical_choices_and_explicit_answers(self):
        form = FitPreferences({})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.parameters(), {})
        self.assertEqual({key for key, _ in form.fields["playstyle"].choices if key}, set(Playstyle.values))
        for key in WEIGHTS:
            self.assertEqual(form.fields[key].choices[0], ("", "No preference"))
            self.assertFalse(FitPreferences({"fit-" + key: "unknown"}).is_valid())
            self.assertEqual(criterion_state(key, "", None), "Not Selected")
        self.assertEqual(criterion_state("mode", "co_op", "Co-op"), "Unknown")
        self.assertEqual(criterion_state("role", "support", {}), "Unknown")


class FitIntegrationTests(TestCase):
    def setUp(self):
        self.owner, self.player, self.other = [User.objects.create_user(username=f"demo-{i}") for i in range(3)]
        setup_demo(self, self.owner, self.player, self.other)
        self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        self.primary = game(igdb_id=900)
        self.team = create_listing(self.owner, make_draft(self.primary), {"support": 1, "builder": 1}, uuid4())
        approve_listing(self.team)
        self.client.force_login(self.player)
        self.details = reverse("teammates:detail", args=[self.team.pk])
        self.answers = {"fit-role": "support", "fit-mode": "co_op", "fit-playstyle": "learning", "fit-objective": "training"}

    def get(self, params, url=None):
        return self.client.get(url or self.details, params, HTTP_HOST="localhost")

    def test_unknown_and_missing_do_not_dilute_the_result(self):
        card = card_data(with_cards(TeamListing.objects.all()).get())
        card["team"].mode = None
        fit = playstyle_fit(card, {"role": "support", "mode": "co_op", "playstyle": "competitive"})
        self.assertEqual(fit["states"], {"role": "Match", "mode": "Unknown", "playstyle": "Mismatch", "objective": "Not Selected"})
        self.assertEqual((fit["evaluated_weight"], fit["matched_weight"]), (55, 35))
        self.assertEqual(fit["value"], 35 / 55)
        self.assertEqual(fit["category"], "Good Fit")
        self.assertEqual(playstyle_fit(card, {"playstyle": "learning", "objective": "training"})["category"],
                         "Not Enough Information")

    def test_canonical_gate_precedes_insufficient_coverage_and_never_uses_titles(self):
        alias = game("Alias", steam_id=800)
        confirmed(800, 900)
        self.assertContains(self.get({**self.answers, "game": alias.pk}), "Great fit")
        different = game(self.primary.title)
        result = self.get({"game": different.pk})
        self.assertContains(result, "Different preferences")
        self.assertContains(result, "This team plays a different game")
        self.assertContains(self.get({"compare": "1"}), "Tell us a little more")
        self.assertNotContains(self.get({"fit-mode": "wrong", "fit-role": "builder"}), "teammates-fit-result")

    def test_occupied_role_matches_and_organizer_is_never_an_open_place(self):
        pending = submit_request(self.other, self.team.pk, "support", uuid4(), self.team.updated_at)
        self.assertContains(self.get(self.answers), "Preferred role available")
        change_participation(self.owner, self.team.pk, pending.pk, ParticipationState.ACCEPTED)
        for role in ("support", "strategist"):
            result = self.get({**self.answers, "fit-role": role})
            self.assertContains(result, "Great fit")
            self.assertContains(result, "Preferred role unavailable")
            self.assertContains(result, "1 open place")
            self.assertNotContains(result, f'data-choose-role="{role}"')
            self.assertNotContains(result, "Strong Fit")
        self.assertContains(self.get({**self.answers, "fit-role": "driver"}), "Good fit")

    def test_discovery_and_library_keep_comparison_separate_from_filters(self):
        LibraryEntry.objects.create(user=self.player, game=self.primary)
        outside = create_listing(self.owner, make_draft(game("Outside")), {"scout": 1}, uuid4())
        approve_listing(outside)
        params = {**self.answers, "fit-role": "driver", "fit-mode": "custom"}
        for path, count in (("teammates:discover", 2), ("teammates:my_games", 1)):
            page = self.get(params, reverse(path))
            self.assertEqual(len(page.context["cards"]), count)
            self.assertContains(page, "Some things in common", count=count)
            self.assertContains(page, "fit-role=driver")
            if count == 1:
                self.assertNotIn(("scout", "Scout"), page.context["suggested_roles"])
                self.assertContains(page, reverse("game_detail", args=[self.primary.pk]))
        self.assertEqual(LibraryEntry.objects.count(), 1)
        self.assertFalse(self.team.participations.exists())
