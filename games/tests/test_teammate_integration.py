from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from games.community_models import Community, Moderation
from games.models import LibraryEntry
from games.services.catalog_merge import CatalogMerge, merge_catalog_games
from games.services.teammate_actions import create_listing
from games.teammate_models import ListingState, TeamListing

from .test_catalog_identity import confirmed
from .test_teammate_foundation import approve_listing, game, make_draft, setup_demo


LOCAL = {"HTTP_HOST": "localhost"}


def game_details(selected):
    return reverse("game_detail", args=[selected.pk])


def related_game(selected):
    return reverse("teammates:related_game", args=[selected.pk])


class TeammateIntegrationTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="demo-owner")
        self.player = User.objects.create_user(username="demo-player")
        self.outside = User.objects.create_superuser(username="outside-demo")
        setup_demo(self, self.owner, self.player)
        self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        self.client.force_login(self.player)
        self.primary = game("Featured Strategy Game", igdb_id=900)
        self.topic = Community.objects.create(name="Strategy Topic", slug="strategy", city_theme="Demo", country_code="BG")

    def listing(self, title, *, selected=None, community=None, approved=True):
        draft = replace(make_draft(selected or self.primary), title=title, community_id=community.pk if community else None)
        team = create_listing(self.owner, draft, {"support": 2}, uuid4())
        if approved:
            approve_listing(team)
        return team

    def test_related_game_and_filtered_discovery_use_canonical_identity(self):
        alias = game("Older Steam Title", steam_id=800)
        self.listing("Legacy team", selected=alias)
        confirmed(800, 900)
        self.listing("Canonical team")
        self.listing("Same title unrelated team", selected=game(self.primary.title))
        shell = self.client.get(game_details(alias), **LOCAL)
        self.assertContains(shell, "Related Demo Teams")
        self.assertContains(shell, related_game(alias))
        self.assertIn("no-store", shell["Cache-Control"])
        for selected in (self.primary, alias):
            with self.subTest(selected=selected):
                response = self.client.get(related_game(selected), **LOCAL)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertContains(response, "Canonical team")
                self.assertContains(response, "Legacy team")
                self.assertNotContains(response, "Same title unrelated team")
                fallback = self.client.get(reverse("teammates:discover"), {"game": selected.pk}, **LOCAL)
                self.assertContains(fallback, f'name="game" value="{selected.pk}"')
                self.assertContains(fallback, "2 teams found")
                self.assertContains(fallback, f"Remove Game filter: {selected.title}")

    def test_expired_links_do_not_fall_back_to_unrelated_teams(self):
        self.listing("Unrelated team")
        Community.objects.filter(pk=self.topic.pk).update(is_active=False)
        for filters in ({"game": 99_999}, {"community": self.topic.pk}):
            with self.subTest(filters=filters):
                result = self.client.get(reverse("teammates:discover"), filters, **LOCAL)
                self.assertContains(result, "This game or community is no longer available")
                self.assertContains(result, "0 teams found")
                self.assertNotContains(result, "Unrelated team")
                self.assertContains(result, "Clear filters")
        fragment = reverse("teammates:related_community", args=[self.topic.pk])
        self.assertEqual(self.client.get(fragment, **LOCAL).status_code, 404)

    def test_preview_remains_correct_after_transactional_catalog_merge(self):
        alias = game("Earlier catalog entry", steam_id=801)
        team = self.listing("Persistent team", selected=alias)
        confirmed(801, 900)
        pair = CatalogMerge(alias.pk, self.primary.pk, 900, 801)
        merge_catalog_games([pair], apply=True)
        team.refresh_from_db()
        self.assertEqual(team.game_id, self.primary.pk)
        result = self.client.get(related_game(self.primary), **LOCAL)
        self.assertContains(result, "Persistent team")
        self.assertContains(result, reverse("teammates:detail", args=[team.pk]))
        self.assertEqual(self.client.get(related_game(alias), **LOCAL).status_code, 404)
        stale = self.client.get(reverse("teammates:discover"), {"game": pair.source_id}, **LOCAL)
        self.assertContains(stale, "0 teams found")

    def test_community_preview_only_shows_approved_open_linked_teams(self):
        self.listing("Approved scoped team", community=self.topic)
        self.listing("Outside community team")
        self.listing("Pending private team", community=self.topic, approved=False)
        rejected = self.listing("Rejected private team", community=self.topic, approved=False)
        closed = self.listing("Closed private team", community=self.topic)
        TeamListing.objects.filter(pk=rejected.pk).update(moderation_status=Moderation.REJECTED)
        TeamListing.objects.filter(pk=closed.pk).update(lifecycle=ListingState.CLOSED)
        details = reverse("community:detail", args=[self.topic.slug])
        fragment = reverse("teammates:related_community", args=[self.topic.pk])
        for headers in ({}, {"HTTP_X_COMMUNITY_FRAGMENT": "1"}):
            self.assertContains(self.client.get(details, **LOCAL, **headers), fragment)
        cards = self.client.get(fragment, **LOCAL)
        self.assertContains(cards, "Approved scoped team")
        for title in ("Outside community team", "Pending private team", "Rejected private team", "Closed private team"):
            self.assertNotContains(cards, title)
        empty_topic = Community.objects.create(name="Empty Topic", slug="empty", city_theme="Demo", country_code="BG")
        browse = self.client.get(reverse("teammates:discover"), {"community": empty_topic.pk}, **LOCAL)
        self.assertContains(browse, "0 teams found")
        self.assertNotContains(browse, "Some filters could not be applied")
        empty = self.client.get(reverse("teammates:related_community", args=[empty_topic.pk]), **LOCAL)
        self.assertContains(empty, "There are no open demo team listings here yet")

    def test_integrations_deny_guests_real_accounts_and_phase_g_mode(self):
        self.listing("Private demo team", community=self.topic)
        community_details = reverse("community:detail", args=[self.topic.slug])
        community_fragment = reverse("teammates:related_community", args=[self.topic.pk])
        library = reverse("library")
        self.assertContains(self.client.get(library, **LOCAL), "Find demo teams")
        with self.settings(COMMUNITY_DEMO=replace(settings.COMMUNITY_DEMO, teammates_enabled=False)):
            self.assertNotContains(self.client.get(community_details, **LOCAL), "Related Demo Teams")
            self.assertNotContains(self.client.get(library, **LOCAL), "Find demo teams")
            self.assertEqual(self.client.get(community_fragment, **LOCAL).status_code, 404)
        for user in (None, self.outside):
            if user:
                self.client.force_login(user)
            else:
                self.client.logout()
            self.assertNotContains(self.client.get(game_details(self.primary), **LOCAL), "Related Demo Teams")
            for path in (related_game(self.primary), community_fragment):
                with CaptureQueriesContext(connection) as captured:
                    result = self.client.get(path, **LOCAL)
                self.assertNotContains(result, "Private demo team", status_code=404)
                self.assertIn("no-store", result["Cache-Control"])
                self.assertFalse(any("games_teamlisting" in query["sql"] for query in captured))
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(related_game(self.primary), **LOCAL, HTTP_FORWARDED="for=127.0.0.1").status_code, 404)

    def test_my_games_links_to_catalog_and_uses_only_saved_games(self):
        target = reverse("teammates:my_games")
        self.assertContains(self.client.get(target, **LOCAL), "Save a game in My Library")
        LibraryEntry.objects.create(user=self.player, game=self.primary)
        self.assertContains(self.client.get(target, **LOCAL), "There are no open demo listings for the games in your library")
        self.listing("A saved game team")
        other = game("Other local game")
        LibraryEntry.objects.create(user=self.owner, game=other)
        self.listing("Team for another library", selected=other)
        own = self.client.get(target, **LOCAL)
        self.assertContains(own, game_details(self.primary))
        self.assertContains(own, "A saved game team")
        self.assertNotContains(own, "Team for another library")
        self.assertEqual(LibraryEntry.objects.filter(user=self.player).count(), 1)

    def test_my_games_query_count_does_not_grow_with_groups(self):
        def capture(count):
            with CaptureQueriesContext(connection) as queries:
                page = self.client.get(reverse("teammates:my_games"), **LOCAL)
            self.assertContains(page, 'class="teammates-game-group"', count=count)
            return len(queries)

        LibraryEntry.objects.create(user=self.player, game=self.primary)
        self.listing("First saved game")
        single = capture(1)
        for index in range(5):
            selected = game(f"Saved game {index}")
            LibraryEntry.objects.create(user=self.player, game=selected)
            self.listing(f"Additional team {index}", selected=selected)
        self.assertEqual(capture(6), single)

    def test_preview_query_count_is_constant_and_cards_are_bounded(self):
        self.listing("First preview", community=self.topic)
        paths = (related_game(self.primary), reverse("teammates:related_community", args=[self.topic.pk]))

        def capture(path, expected_cards):
            with CaptureQueriesContext(connection) as captured:
                result = self.client.get(path, **LOCAL)
            self.assertContains(result, 'class="teammates-card"', count=expected_cards)
            self.assertEqual(sum('FROM "games_teamposition"' in query["sql"] for query in captured), 1)
            return len(captured)

        single = [capture(path, 1) for path in paths]
        for index in range(7):
            self.listing(f"Extra preview {index}", community=self.topic)
        self.assertEqual([capture(path, 3) for path in paths], single)
        with CaptureQueriesContext(connection) as captured:
            self.assertContains(self.client.get(game_details(self.primary), **LOCAL), "Related Demo Teams")
        self.assertFalse(any("games_teamlisting" in query["sql"] for query in captured))
