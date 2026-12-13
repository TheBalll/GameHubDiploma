from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from games.community_models import Community
from games.models import LibraryEntry
from games.services.teammate_actions import change_participation, create_listing, submit_request
from games.teammate_models import ListingState, ParticipationState, TeamListing
from games.teammate_options import GameMode, Playstyle

from .test_catalog_identity import confirmed
from .test_teammate_foundation import approve_listing, game, make_draft, setup_demo


HTML = {"HTTP_HOST": "localhost"}
FRAGMENT = {**HTML, "HTTP_X_TEAMMATES_FRAGMENT": "1"}


class TeammateDiscoveryTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner")
        self.player = User.objects.create_user(username="player")
        self.outsider = User.objects.create_superuser(username="outside")
        self.primary = game("Star Demo", igdb_id=900)
        self.other = game("No Cover")
        self.primary.background_image = "/games-demo-assets/star.png"
        self.primary.save(update_fields=["background_image"])
        setup_demo(self, self.owner, self.player)
        self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        self.discover = reverse("teammates:discover")
        self.client.force_login(self.player)

    def listing(self, title, *, selected=None, roles=None, approved=True, **details):
        draft = replace(make_draft(selected or self.primary), title=title, **details)
        team = create_listing(self.owner, draft, roles or {"support": 1}, uuid4())
        if approved:
            approve_listing(team)
        return team

    def detail_url(self, team):
        return reverse("teammates:detail", args=[team.pk])

    def test_denies_all_reads_before_querying_teammate_tables(self):
        team = self.listing("Allowed demo listing")
        for kwargs in ({"REMOTE_ADDR": "192.0.2.1"}, {"HTTP_X_FORWARDED_FOR": "127.0.0.1"}):
            with self.subTest(kwargs=kwargs), CaptureQueriesContext(connection) as queries:
                response = self.client.get(self.discover, **FRAGMENT, **kwargs)
                self.assertEqual(response.status_code, 404)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertFalse(any("games_teamlisting" in query["sql"] for query in queries))
        with self.settings(COMMUNITY_DEMO=replace(settings.COMMUNITY_DEMO, teammates_enabled=False)):
            self.assertEqual(self.client.get(self.discover, **HTML).status_code, 404)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.detail_url(team), **HTML).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.discover, **HTML).status_code, 404)

    def test_discover_and_details_hide_inactive_unmoderated_and_unlisted_owners(self):
        visible = self.listing("Safe open team")
        pending = self.listing("Private pending team", approved=False)
        closed = self.listing("Private closed team")
        unlisted_owner = self.listing("Owner removed from the demo")
        inactive = Community.objects.create(name="Private club", slug="private", city_theme="Demo", country_code="BG")
        hidden = self.listing("Inactive group team", community_id=inactive.pk)
        Community.objects.filter(pk=inactive.pk).update(is_active=False)
        TeamListing.objects.filter(pk=closed.pk).update(lifecycle=ListingState.CLOSED)
        TeamListing.objects.filter(pk=unlisted_owner.pk).update(owner=self.outsider)
        page = self.client.get(self.discover, **HTML)
        self.assertContains(page, visible.title)
        for team in (pending, closed, unlisted_owner, hidden):
            self.assertNotContains(page, team.title)
            self.assertEqual(self.client.get(self.detail_url(team), **HTML).status_code, 404)
        self.assertContains(self.client.get(self.detail_url(visible), **HTML), "Organizer")
        self.assertEqual(self.client.post(self.discover, **HTML).status_code, 405)

    def test_filter_combination_and_pending_places(self):
        team = self.listing("Practice Together", roles={"support": 2, "scout": 1})
        self.listing("Not a match", selected=self.other, mode=GameMode.MULTIPLAYER, playstyle=Playstyle.CREATIVE)
        request = submit_request(self.player, team.pk, "support", uuid4(), team.updated_at)
        response = self.client.get(self.discover, {
            "q": "Star Demo", "mode": "co_op", "playstyle": "learning", "role": "support", "category": "moba",
            "capacity": "small", "places": "3", "genre": "Strategy", "objective": "training",
        }, **FRAGMENT)
        self.assertContains(response, "Practice Together")
        self.assertContains(response, "3 open places")
        self.assertNotContains(response, "Not a match")
        self.assertNotContains(response, "<!DOCTYPE html>")
        self.assertIn("X-Teammates-Fragment", response["Vary"])
        change_participation(self.owner, team.pk, request.pk, ParticipationState.ACCEPTED)
        self.assertContains(self.client.get(self.discover, {"places": "3"}, **HTML), "No matching demo teams")
        self.assertContains(self.client.get(self.discover, {"category": "tactical", "role": "support"}, **HTML), "No matching demo teams")

    def test_pagination_artwork_fallback_sort_and_invalid_filter(self):
        for index in range(13):
            self.listing(f"Crew {index:02}", selected=self.other)
        page_one = self.client.get(self.discover, {"q": "Crew", "sort": "updated"}, **HTML)
        self.assertContains(page_one, "13 teams found")
        self.assertContains(page_one, "Page 1 of 2")
        self.assertContains(page_one, "data-no-art", count=12)
        self.assertNotContains(page_one, "Crew 00")
        page_two = self.client.get(self.discover, {"q": "Crew", "sort": "updated", "page": "2"}, **FRAGMENT)
        self.assertContains(page_two, "Crew 00")
        self.assertContains(page_two, "q=Crew&amp;sort=updated&amp;page=1")
        invalid = self.client.get(self.discover, {"role": "unknown", "q": "Crew 00"}, **HTML)
        self.assertContains(invalid, "Some filters could not be applied")
        self.assertContains(invalid, "1 team found")

    def test_library_uses_confirmed_identifiers_and_groups_matches_once(self):
        alias = game("Steam Alias", steam_id=800)
        alias_listing = self.listing("An older listing", selected=alias)
        confirmed(800, 900)
        self.listing("A canonical listing")
        self.listing("Outside the library", selected=self.other)
        LibraryEntry.objects.create(user=self.player, game=alias)
        LibraryEntry.objects.create(user=self.player, game=self.primary)
        mine = reverse("teammates:my_games")
        page = self.client.get(mine, **HTML)
        self.assertContains(page, "From your GameHub library", count=1)
        self.assertContains(page, '"/games-demo-assets/star.png"', count=2)
        self.assertContains(page, self.detail_url(alias_listing))
        self.assertContains(page, "A canonical listing")
        self.assertNotContains(page, "Outside the library")
        self.assertEqual(LibraryEntry.objects.filter(user=self.player).count(), 2)
        self.assertContains(self.client.get(mine, {"q": "Star Demo"}, **HTML), "2 teams found")
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(mine, **HTML), "No matching demo teams")

    def test_query_count_is_independent_of_the_number_of_cards(self):
        self.listing("First crew")
        with CaptureQueriesContext(connection) as small:
            self.assertContains(self.client.get(self.discover, **FRAGMENT), "1 team found")
        for index in range(8):
            self.listing(f"More crews {index}")
        with CaptureQueriesContext(connection) as many:
            self.assertContains(self.client.get(self.discover, **FRAGMENT), "9 teams found")
        self.assertEqual(len(small), len(many))

    def test_equal_sort_values_keep_stable_page_boundaries_in_both_lists(self):
        LibraryEntry.objects.create(user=self.player, game=self.primary)
        teams = [self.listing(f"Same game {index}") for index in range(13)]
        TeamListing.objects.update(created_at=teams[0].created_at, updated_at=teams[0].updated_at)
        expected = [team.pk for team in reversed(teams)]
        for path in (self.discover, reverse("teammates:my_games")):
            for sort in ("newest", "updated", "open", "game"):
                with self.subTest(path=path, sort=sort):
                    with CaptureQueriesContext(connection) as first:
                        page = self.client.get(path, {"sort": sort}, **FRAGMENT)
                    with CaptureQueriesContext(connection) as last:
                        more = self.client.get(path, {"sort": sort, "page": 2}, **FRAGMENT)
                    self.assertEqual(len(first), len(last))
                    self.assertEqual([card["team"].pk for card in page.context["cards"] + more.context["cards"]], expected)
                    self.assertContains(page, "data-next-page")
                    self.assertContains(page, "Apply filters")
                    self.assertContains(page, "Page 1 of 2")
                    self.assertContains(more, 'data-team-id="', count=1)
                    if path != self.discover:
                        for result in (page, more):
                            self.assertContains(result, f'data-group="{self.primary.pk}"', count=1)

    def test_navigation_scope_changes_with_session_and_login_help_is_demo_only(self):
        team = self.listing("Back to my results")
        scope = self.client.get(self.discover, **HTML).context["navigation_scope"]
        self.assertEqual(self.client.get(self.detail_url(team), **HTML).context["navigation_scope"], scope)
        self.assertEqual(self.client.get(self.discover, **FRAGMENT).context["navigation_scope"], scope)
        self.client.logout()
        self.client.force_login(self.player)
        self.assertNotEqual(self.client.get(self.discover, **FRAGMENT).context["navigation_scope"], scope)
        self.client.force_login(self.owner)
        self.assertNotEqual(self.client.get(self.discover, **FRAGMENT).context["navigation_scope"], scope)
        self.client.logout()
        login = reverse("login")
        demo_login = self.client.get(login, **HTML)
        self.assertContains(demo_login, "Demo Player 01")
        self.assertNotContains(demo_login, reverse("register"))
        for request in (self.client.get, self.client.post):
            self.assertRedirects(request(reverse("register"), **HTML), login, fetch_redirect_response=False)
        with self.settings(COMMUNITY_DEMO=None):
            regular = self.client.get(login, **HTML)
            self.assertNotContains(regular, "Demo Player 01")
            self.assertContains(regular, reverse("register"))
            self.assertEqual(self.client.get(reverse("register"), **HTML).status_code, 200)
