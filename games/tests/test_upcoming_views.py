from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
import re
from dataclasses import replace
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.cache import cache
from django.db import connection, connections
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from requests import Timeout

from games.models import Game, IgdbGameMetadata, LibraryEntry, SteamIgdbIdentity
from games.recommendation_views import ADD_TOKEN_SALT as RECOMMENDATION_SALT
from games.services.upcoming_catalog import CATALOG_KEY, MAX_PAGE
from games.services.upcoming_games import (
    EXACT_FORMAT,
    Platform,
    Release,
    UpcomingCatalog,
    UpcomingGame,
    fetch_upcoming_games,
    normalize_release_window,
)
from games.upcoming_views import ADD_TOKEN_MAX_AGE, ADD_TOKEN_SALT, add_upcoming_igdb_game

from .test_catalog_identity import confirmed
from .test_upcoming_games import LOOKUPS, MAC, PC, TODAY, game, release


NOW = datetime(2026, 11, 29, 17, tzinfo=UTC)


def upcoming_game(pk, title, *records, genres=("Adventure",), has_url=True):
    releases = []
    for record in records:
        window = normalize_release_window(record, LOOKUPS)
        platform = Platform(record["platform"]["id"], record["platform"]["name"])
        countdown = (window.start - TODAY).days if window.precision == EXACT_FORMAT else None
        releases.append(Release(platform, "worldwide", "Full Release", window, countdown))
    slug = f"example-{pk}"
    return UpcomingGame(pk, title, slug, f"https://www.igdb.com/games/{slug}" if has_url else None, None,
                        genres, tuple(releases))


def add_token(user, igdb_id, salt=ADD_TOKEN_SALT):
    return signing.dumps([user.pk, igdb_id], salt=salt)


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                                      "LOCATION": "upcoming-view-tests"}})
class UpcomingViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.player = get_user_model().objects.create_user("upcoming-player")
        cls.other = get_user_model().objects.create_user("upcoming-other")

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.now = NOW
        self.start_patch("games.services.upcoming_catalog.timezone.now", side_effect=lambda: self.now)
        self.lookups = self.start_patch("games.services.upcoming_catalog.load_igdb_lookups", return_value=LOOKUPS)
        self.fetch = self.start_patch("games.services.upcoming_catalog.fetch_upcoming_games")
        self.start_patch("games.services.upcoming_catalog.load_steam_popularity_type", return_value=84)
        self.popularity = self.start_patch("games.services.upcoming_catalog.fetch_steam_popularity", return_value={})
        self.start_patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP request"))
        self.url = reverse("upcoming_data")

    def start_patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def provide(self, *near, later=(), limited=()):
        self.fetch.return_value = UpcomingCatalog(TODAY, near, tuple(later), tuple(limited))

    def read(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_shell_and_home_render_without_fetching_catalog(self):
        shell = self.client.get(reverse("upcoming"))
        self.assertContains(shell, "Upcoming Games")
        self.assertContains(shell, self.url)
        self.assertIn("csrftoken", shell.cookies)
        self.assertContains(shell, f'class="gh-nav-link" href="{reverse("games_list")}" aria-current="page"')
        home = self.client.get(reverse("home"))
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "View All Upcoming")
        self.assertContains(home, 'data-mode="preview"')
        self.fetch.assert_not_called()

    def test_upcoming_shell_publishes_the_current_month_horizon_without_fetching_catalog(self):
        cases = (
            (datetime(2026, 12, 31, 23, 59, tzinfo=UTC), "2026-12", "2027-01", "2028-12"),
            (datetime(2027, 1, 1, 0, 0, tzinfo=UTC), "2027-01", "2027-02", "2029-01"),
        )
        for now, first, second, last in cases:
            with self.subTest(today=now):
                self.now = now
                shell = self.client.get(reverse("upcoming"), {"month": first})
                self.assertContains(shell, '<option value="custom">Custom Period</option>', html=True)
                self.assertContains(shell, 'id="upcoming-month-options"')
                months = shell.context["release_months"]
                self.assertEqual(len(months), 25)
                self.assertEqual(months[0]["value"], first)
                self.assertEqual(months[-1]["value"], last)
                self.assertEqual(months[1]["value"], second)
        self.fetch.assert_not_called()
        self.popularity.assert_not_called()

    def test_card_refresh_returns_only_the_requested_eligible_igdb_id(self):
        self.provide(
            upcoming_game(1, "Same Title", release()),
            upcoming_game(2, "Same Title", release(platform=MAC)),
        )
        self.client.force_login(self.player)
        initial = self.read()
        refresh = self.read(igdb_id=2, platform=MAC[0])
        self.assertEqual(refresh["catalog_version"], initial["catalog_version"])
        self.assertEqual(refresh["total"], 1)
        self.assertEqual(refresh["items"][0]["igdb_id"], 2)
        token = refresh["items"][0]["library_action"]["token"]
        self.assertEqual(signing.loads(token, salt=ADD_TOKEN_SALT), [self.player.pk, 2])
        self.assertEqual(self.read(igdb_id=2, platform=PC[0])["status"], "empty")
        invalid = self.client.get(self.url, {"igdb_id": 0})
        self.assertEqual(invalid.status_code, 400)
        self.fetch.assert_called_once()
        self.assertFalse(Game.objects.exists())

    def test_local_ajax_add_records_a_date_and_preserves_it_on_repeat(self):
        local = Game.objects.create(title="Local Release", igdb_id=1, release_year=2027)
        self.provide(upcoming_game(1, "Local Release", release()))
        self.client.force_login(self.player)
        action = self.read()["items"][0]["library_action"]
        self.assertEqual(action["kind"], "local")
        self.assertEqual(action["url"], reverse("add_to_library", args=[local.pk]))
        response = self.client.post(action["url"], HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["created"])
        entry = LibraryEntry.objects.get(user=self.player, game=local)
        self.assertTrue(timezone.is_aware(entry.added_at))
        LibraryEntry.objects.filter(pk=entry.pk).update(status="playing")

        response = self.client.post(action["url"], HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["created"])
        self.assertEqual(response.json()["library_status"], "playing")
        self.assertEqual(LibraryEntry.objects.get(pk=entry.pk).added_at, entry.added_at)

    def test_preview_and_catalog_share_one_snapshot_and_four_card_preview(self):
        rows = [upcoming_game(pk, f"Game {pk:02d}", release()) for pk in range(1, 29)]
        self.provide(*rows, limited=("near_exact",))
        preview = self.read(mode="preview")
        catalog = self.read()
        self.assertEqual(preview["catalog_version"], catalog["catalog_version"])
        self.assertEqual(preview["cache"]["freshness"], "fresh")
        self.assertEqual(preview["items"], catalog["items"][:4])
        self.assertEqual(preview["total"], 28)
        self.assertEqual(preview["pagination"], {"page": 1, "page_size": 4, "has_more": False, "next_page": None})
        self.assertTrue(catalog["limited"])
        self.assertEqual(catalog["limited_sources"], ["near_exact"])
        self.fetch.assert_called_once()
        self.lookups.assert_called_once()

    def test_warm_filters_and_next_page_send_no_requests_to_igdb(self):
        self.fetch.side_effect = fetch_upcoming_games

        def provider(endpoint, query):
            if endpoint == "games":
                return [game(pk, release()) for pk in range(1, 26)]
            return [
                {"name": name, "result": [{"game": pk} for pk in range(1, 26)] if name == "near_exact" else []}
                for name in re.findall(r'query release_dates "(\w+)"', query)
            ]

        with patch("games.services.upcoming_games.query_igdb", side_effect=provider) as api:
            first = self.read()
            self.assertEqual(first["total"], 25)
            self.assertEqual(self.read(mode="preview")["catalog_version"], first["catalog_version"])
            self.assertEqual(self.read(platform=PC[0], sort="title_desc")["total"], 25)
            self.assertEqual(len(self.read(page=2, version=first["catalog_version"])["items"]), 1)
            self.assertEqual([call.args[0] for call in api.call_args_list], ["multiquery", "games"])

    def test_search_genre_and_dynamic_filter_choices(self):
        self.provide(
            upcoming_game(1, "New Moon", release(), genres=("Puzzle", "Adventure")),
            upcoming_game(2, "Moon Hill", release(platform=MAC), genres=("RPG",)),
            upcoming_game(3, "River", release(), genres=("Adventure",)),
        )
        data = self.read(q=" MOON ", genre="puzzle")
        self.assertEqual([item["igdb_id"] for item in data["items"]], [1])
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["available_filters"]["genres"], ["Adventure", "Puzzle", "RPG"])
        self.assertEqual(data["available_filters"]["platforms"], [{"id": MAC[0], "name": "Mac"},
                                                                 {"id": PC[0], "name": "Windows"}])
        self.assertEqual(len(data["available_filters"]["periods"]), 5)
        self.assertEqual(len(data["available_filters"]["sorts"]), 5)
        self.assertEqual(len(data["available_filters"]["months"]), 25)
        self.assertEqual(self.read(q="nobody")["status"], "empty")
        self.fetch.assert_called_once()

    def test_all_periods_and_matching_platform_dates(self):
        self.provide(
            upcoming_game(
                1, "Ports", release(date(2026, 12, 4)), release(date(2027, 7, 1), platform=MAC),
            ),
            upcoming_game(2, "Year Window", release(date(2027, 12, 31), precision="YYYY")),
            upcoming_game(3, "Months", release(date(2027, 2, 20))),
            upcoming_game(4, "Half", release(date(2027, 5, 12))),
            upcoming_game(5, "Two Horizons", release(date(2026, 12, 5)),
                          release(date(2028, 3, 1), platform=MAC)),
            later=[upcoming_game(6, "Next Year", release(date(2028, 4, 10)))],
        )
        cases = (
            ("next_30_days", {1, 5}),
            ("next_3_months", {1, 2, 3, 5}),
            ("next_6_months", {1, 2, 3, 4, 5}),
            ("next_12_months", {1, 2, 3, 4, 5}),
            ("later", {2, 5, 6}),
        )
        for period, expected in cases:
            with self.subTest(period=period):
                data = self.read(period=period)
                self.assertEqual({item["igdb_id"] for item in data["items"]}, expected)
        self.assertEqual(self.read(period="next_30_days", platform=MAC[0])["total"], 0)
        match = self.read(period="next_12_months", platform=MAC[0])["items"][0]
        self.assertEqual(match["release"]["start"], "2027-07-01")
        self.assertEqual(match["release"]["platform_id"], MAC[0])
        match = self.read(period="later", platform=MAC[0])["items"][0]
        self.assertEqual(match["igdb_id"], 5)
        self.assertEqual(match["release"]["start"], "2028-03-01")
        self.fetch.assert_called_once()

    def test_all_sorts_use_stable_ties(self):
        self.provide(
            upcoming_game(3, "Beta", release(date(2026, 12, 5))),
            upcoming_game(9, "Echo", release()),
            upcoming_game(2, "Echo", release()),
            upcoming_game(4, "Alpha", release(date(2026, 12, 5))),
        )
        for sort, ids in (
            ("date_asc", [2, 9, 4, 3]), ("date_desc", [4, 3, 2, 9]),
            ("title_asc", [4, 3, 2, 9]), ("title_desc", [2, 9, 3, 4]),
        ):
            with self.subTest(sort=sort):
                self.assertEqual([row["igdb_id"] for row in self.read(sort=sort)["items"]], ids)

    def test_rejects_invalid_duplicate_unknown_and_unbounded_parameters(self):
        for params in (
            {"q": "x" * 121}, {"genre": "x" * 101}, {"platform": 0}, {"platform": 2**63},
            {"period": "any"}, {"period": "custom"}, {"sort": "random"}, {"mode": "all"}, {"page_size": 500},
            {"page": 0}, {"page": MAX_PAGE + 1, "version": "a" * 32 + ".2026-11-29"}, {"page": 2},
            {"version": "bad"}, {"source": "steam"}, {"month": "2027-13"}, {"month": "0000-02"},
            {"month": "2027-02-01"}, {"platform": "invalid"},
            {"version": "a" * 32 + ".2026-99-99"}, {"q": ["one", "two"]},
            {"mode": "preview", "page": 2, "version": "a" * 32 + ".2026-11-29"},
        ):
            with self.subTest(params=params):
                response = self.client.get(self.url, params)
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()["errors"])
        self.fetch.assert_not_called()

    def test_pages_share_a_version_and_replaced_version_requests_must_restart(self):
        self.provide(*(upcoming_game(pk, f"Game {pk:02d}", release()) for pk in range(1, 55)))
        first = self.read()
        second = self.read(page=2, version=first["catalog_version"])
        last = self.read(page=3, version=first["catalog_version"])
        self.assertEqual(first["total"], 54)
        self.assertEqual(second["catalog_version"], first["catalog_version"])
        self.assertEqual([item["igdb_id"] for result in (first, second, last) for item in result["items"]],
                         list(range(1, 55)))
        self.assertEqual(first["pagination"], {"page": 1, "page_size": 24, "has_more": True, "next_page": 2})
        self.assertEqual(last["pagination"], {"page": 3, "page_size": 24, "has_more": False, "next_page": None})
        self.fetch.assert_called_once()
        self.now += timedelta(hours=1)
        still_pinned = self.read(page=2, version=first["catalog_version"])
        self.assertEqual(still_pinned["cache"]["freshness"], "stale")
        self.fetch.assert_called_once()
        new = self.read()
        self.assertNotEqual(new["catalog_version"], first["catalog_version"])
        self.assertEqual(self.fetch.call_count, 2)
        old = self.client.get(self.url, {"page": 2, "version": first["catalog_version"]})
        self.assertEqual((old.status_code, old.json()), (409, {"status": "catalog_changed", "restart": True}))
        self.assertEqual(self.fetch.call_count, 2)

    def test_combined_month_platform_genre_and_sort_match_the_same_release(self):
        self.provide(
            upcoming_game(1, "Moon", release(date(2027, 2, 1), precision="YYYYQ1"), genres=("Action",)),
            upcoming_game(2, "Moon", release(date(2027, 2, 6)), release(date(2027, 4, 5), platform=MAC)),
            upcoming_game(3, "Bloom", release(date(2028, 2, 8)), genres=("Action",)),
            upcoming_game(4, "Moon Rise", release(date(2027, 2, 6)), genres=("Action",)),
            upcoming_game(5, "Moon Year", release(date(2027, 12, 31), precision="YYYY"), genres=("Action",)),
            upcoming_game(6, "Moon March", release(date(2027, 3, 5), precision="YYYYMM"), genres=("Action",)),
        )
        self.popularity.return_value = {4: 2.0, 5: 1.0}
        first = self.read()
        self.assertEqual(first["available_filters"]["months"][0], {"value": "2026-11", "label": "November 2026"})
        self.assertEqual(first["available_filters"]["months"][-1], {"value": "2028-11", "label": "November 2028"})
        params = {
            "month": "2027-02", "q": "moon", "genre": "action", "platform": PC[0],
            "version": first["catalog_version"],
        }
        for sort, expected in (("title_asc", [1, 4, 5]), ("most_anticipated", [4, 5, 1])):
            result = self.read(**params, sort=sort)
            self.assertEqual([row["igdb_id"] for row in result["items"]], expected)
        result = self.read(**params, sort="most_anticipated")
        self.assertEqual(result["filters"]["month"], "2027-02")
        dates = {row["igdb_id"]: row["release"] for row in result["items"]}
        self.assertEqual(dates[1]["display_date"], "Q1 2027")
        self.assertIsNone(dates[1]["countdown_days"])
        self.assertEqual(dates[5]["display_date"], "2027")
        self.assertEqual(self.read(month="2027-02", platform=MAC[0])["items"], [])
        self.assertEqual([row["igdb_id"] for row in self.read(month="2028-02")["items"]], [3])
        self.assertEqual(self.read(month="2029-01")["items"], [])
        self.fetch.assert_called_once()
        self.popularity.assert_called_once()

    def test_most_anticipated_and_home_preview_share_data_and_fall_back_by_date(self):
        self.provide(
            upcoming_game(1, "Soonest", release(date(2026, 12, 1))),
            upcoming_game(2, "Second", release(date(2026, 12, 2))),
            upcoming_game(3, "Third", release(date(2026, 12, 3))),
            upcoming_game(11, "Wishlisted", release(date(2027, 2, 3))),
            upcoming_game(12, "Almost here", release(date(2026, 12, 29))),
            upcoming_game(13, "Most wishlisted", release(date(2027, 3, 1))),
            replace(upcoming_game(14, "Already released elsewhere", release(date(2026, 12, 22))), has_released=True),
        )
        self.popularity.return_value = {14: 0.9, 13: 0.8, 11: 0.5, 12: 0.5}
        catalog = self.read(sort="most_anticipated")
        self.assertEqual([row["igdb_id"] for row in catalog["items"]], [14, 13, 12, 11, 1, 2, 3])
        self.assertTrue(catalog["has_interest"])
        self.assertTrue(all("score" not in row for row in catalog["items"]))
        preview = self.read(mode="preview")
        self.assertEqual([row["igdb_id"] for row in preview["items"]], [13, 12, 11, 1])
        self.assertEqual(preview["catalog_version"], catalog["catalog_version"])
        self.assertFalse(self.read(sort="most_anticipated", q="Soonest")["has_interest"])
        self.fetch.assert_called_once()
        self.popularity.assert_called_once()

    def test_public_and_authenticated_actions_and_private_status_overlay(self):
        local = Game.objects.create(title="Direct", release_year=2027, igdb_id=1)
        LibraryEntry.objects.create(user=self.player, game=local, status="completed")
        self.provide(
            upcoming_game(1, "Direct", release()), upcoming_game(2, "External", release()),
            upcoming_game(3, "No Link", release(), has_url=False),
        )
        guest = self.client.get(self.url)
        self.assertEqual(guest.status_code, 200)
        guest_cards = {item["igdb_id"]: item for item in guest.json()["items"]}
        self.assertEqual(guest_cards[1]["details_action"]["url"], reverse("game_detail", args=[local.pk]))
        self.assertEqual(guest_cards[2]["details_action"]["url"], "https://www.igdb.com/games/example-2")
        self.assertEqual(guest_cards[2]["library_action"]["kind"], "sign_in")
        self.assertIsNone(guest_cards[3]["details_action"])
        self.assertIsNone(guest_cards[1]["library_status"])

        self.client.force_login(self.player)
        authenticated = self.client.get(self.url)
        self.assertIn("private", authenticated["Cache-Control"])
        self.assertIn("no-store", authenticated["Cache-Control"])
        cards = {item["igdb_id"]: item for item in authenticated.json()["items"]}
        self.assertEqual(cards[1]["game_id"], local.pk)
        self.assertEqual(cards[1]["library_status"], "completed")
        self.assertEqual(cards[1]["library_action"]["url"], reverse("add_to_library", args=[local.pk]))
        self.assertEqual(cards[2]["details_action"], {
            "kind": "import", "method": "POST", "url": reverse("import_igdb_game", args=[2]),
        })
        token = cards[2]["library_action"]["token"]
        self.assertEqual(signing.loads(token, salt=ADD_TOKEN_SALT), [self.player.pk, 2])
        self.client.force_login(self.other)
        other = {item["igdb_id"]: item for item in self.read()["items"]}
        self.assertIsNone(other[1]["library_status"])
        self.assertNotEqual(other[2]["library_action"]["token"], token)
        snapshot = repr(cache.get(CATALOG_KEY))
        self.assertNotIn("completed", snapshot)
        self.assertNotIn(token, snapshot)
        self.fetch.assert_called_once()

    def test_confirmed_aliases_are_reused_without_selecting_between_conflicting_records(self):
        direct = Game.objects.create(title="Direct", release_year=2027, igdb_id=1)
        alias_one = Game.objects.create(title="Alias One", release_year=2027, steam_id=201)
        alias_two = Game.objects.create(title="Alias Two", release_year=2027, steam_id=202)
        other_alias = Game.objects.create(title="Alias Three", release_year=2027, steam_id=203)
        different_id = Game.objects.create(title="Different IGDB", release_year=2027, steam_id=204, igdb_id=5)
        unique_alias = Game.objects.create(title="Unique alias", release_year=2027, steam_id=205)
        unknown_alias = Game.objects.create(title="Unknown type alias", release_year=2027, steam_id=206)
        for app, target in ((201, 1), (202, 2), (203, 2), (204, 3), (205, 4), (206, 6)):
            confirmed(app, target, full_game=app != 206)
        LibraryEntry.objects.create(user=self.player, game=alias_two, status="playing")
        self.provide(*(upcoming_game(pk, f"Card {pk}", release()) for pk in (1, 2, 3, 4, 5, 6)))
        self.client.force_login(self.player)
        items = {item["igdb_id"]: item for item in self.read()["items"]}
        self.assertEqual([items[pk]["game_id"] for pk in (1, 2, 3, 4, 5, 6)],
                         [direct.pk, None, None, unique_alias.pk, different_id.pk, None])
        self.assertNotIn(items[2]["game_id"], (alias_one.pk, alias_two.pk, other_alias.pk))
        with patch("games.services.library_entries.fetch_igdb_game_defaults") as fetch:
            response = self.client.post(reverse("add_upcoming_igdb_game", args=[2]), {"token": add_token(self.player, 2)})
            self.assertEqual(response.status_code, 409)
            response = self.client.post(reverse("add_upcoming_igdb_game", args=[4]), {"token": add_token(self.player, 4)})
            self.assertEqual(response.json()["game_id"], unique_alias.pk)
            response = self.client.post(reverse("add_upcoming_igdb_game", args=[6]), {"token": add_token(self.player, 6)})
            self.assertEqual(response.status_code, 409)
            self.assertFalse(LibraryEntry.objects.filter(user=self.player, game=unknown_alias).exists())
            self.assertEqual(LibraryEntry.objects.get(user=self.player, game=alias_two).status, "playing")
            fetch.assert_not_called()

    def test_steam_store_links_use_only_unambiguous_confirmed_app_ids(self):
        first = IgdbGameMetadata.objects.create(igdb_id=1)
        second = IgdbGameMetadata.objects.create(igdb_id=2)
        for app, metadata in ((201, first), (202, second), (203, second)):
            SteamIgdbIdentity.objects.create(
                steam_app_id=app, metadata=metadata, status=SteamIgdbIdentity.Status.MATCHED, last_checked=NOW,
            )
        SteamIgdbIdentity.objects.create(
            steam_app_id=204, candidate_igdb_ids=[3], status=SteamIgdbIdentity.Status.CONFLICT, last_checked=NOW,
        )
        self.provide(*(upcoming_game(pk, "Shared Title", release()) for pk in (1, 2, 3)))
        cards = self.read()["items"]
        self.assertEqual([card["igdb_id"] for card in cards], [1, 2, 3])
        self.assertEqual(cards[0]["steam_store_url"], "https://store.steampowered.com/app/201/")
        self.assertEqual(cards[0]["details_action"]["kind"], "igdb")
        self.assertTrue(all(card["steam_store_url"] is None for card in cards[1:]))
        self.assertFalse(Game.objects.exists())

    def test_igdb_steam_references_extend_coverage_without_writing_or_linking_conflicting_ids(self):
        mapped = IgdbGameMetadata.objects.create(igdb_id=2)
        SteamIgdbIdentity.objects.create(
            steam_app_id=102, metadata=mapped, status=SteamIgdbIdentity.Status.MATCHED, last_checked=NOW,
        )
        SteamIgdbIdentity.objects.create(
            steam_app_id=103, candidate_igdb_ids=[3], status=SteamIgdbIdentity.Status.CONFLICT, last_checked=NOW,
        )
        claims = ((101,), (102,), (103,), (102,), (105, 106), (107,), (107,))
        games = tuple(replace(upcoming_game(pk, "Same Title", release()), steam_app_ids=ids)
                      for pk, ids in enumerate(claims, 1))
        self.fetch.return_value = UpcomingCatalog(TODAY, games, (), (), shared_steam_ids=frozenset({102, 107}))
        with CaptureQueriesContext(connection) as queries:
            items = self.read()["items"]
        self.assertEqual([item["igdb_id"] for item in items], list(range(1, 8)))
        self.assertEqual([item["steam_store_url"] for item in items], [
            "https://store.steampowered.com/app/101/", "https://store.steampowered.com/app/102/",
            None, None, None, None, None,
        ])
        self.assertEqual(len(queries), 2)
        self.assertEqual(SteamIgdbIdentity.objects.count(), 2)
        self.assertFalse(Game.objects.exists())

    def test_coverage_supports_stable_seventh_and_tenth_pages(self):
        self.provide(*(upcoming_game(pk, f"Game {pk:03d}", release()) for pk in range(1, 241)))
        first = self.read()
        seventh = self.read(page=7, version=first["catalog_version"])
        last = self.read(page=10, version=first["catalog_version"])
        self.assertEqual(first["total"], 240)
        self.assertEqual([item["igdb_id"] for item in seventh["items"]], list(range(145, 169)))
        self.assertEqual([item["igdb_id"] for item in last["items"]], list(range(217, 241)))
        self.assertEqual(last["pagination"], {"page": 10, "page_size": 24, "has_more": False, "next_page": None})
        self.fetch.assert_called_once()

    def test_read_has_constant_sql_cost_and_no_database_writes_for_24_cards(self):
        rows = [upcoming_game(pk, f"Game {pk:02d}", release()) for pk in range(1, 25)]
        Game.objects.bulk_create([Game(title=row.title, igdb_id=row.igdb_id, release_year=2027) for row in rows[:12]])
        self.provide(*rows)
        with CaptureQueriesContext(connection) as guest_queries:
            self.assertEqual(len(self.read()["items"]), 24)
        self.assertEqual(len(guest_queries), 2)
        self.client.force_login(self.player)
        with CaptureQueriesContext(connection) as member_queries:
            self.assertEqual(len(self.read()["items"]), 24)
        self.assertEqual(len(member_queries), 5)
        for query in [*guest_queries.captured_queries, *member_queries.captured_queries]:
            self.assertTrue(query["sql"].lstrip().upper().startswith("SELECT"))
        self.assertEqual(Game.objects.count(), 12)
        self.assertFalse(LibraryEntry.objects.exists())

    def test_empty_and_unavailable_are_distinct_and_retry_header_contains_no_exception(self):
        self.provide()
        empty = self.read()
        self.assertEqual((empty["status"], empty["total"], empty["items"]), ("empty", 0, []))
        cache.clear()
        self.fetch.side_effect = Timeout("provider internal error")
        first = self.client.get(self.url)
        second = self.client.get(self.url)
        self.assertEqual((first.status_code, second.status_code), (503, 503))
        self.assertEqual(first.json()["status"], "unavailable")
        self.assertEqual(first["Retry-After"], "60")
        self.assertNotContains(first, "provider internal error", status_code=503)
        self.assertEqual(self.fetch.call_count, 2)

    def test_csrf_authentication_and_invalid_expired_or_cross_action_tokens(self):
        url = reverse("add_upcoming_igdb_game", args=[99])
        signed = add_token(self.player, 99)
        self.assertEqual(self.client.post(url, {"token": signed}).status_code, 401)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.player)
        csrf = browser.get(reverse("upcoming")).cookies["csrftoken"].value
        with patch("games.services.game_import.get_game_by_id") as fetch:
            self.assertEqual(browser.get(url).status_code, 405)
            self.assertEqual(browser.post(url, {"token": signed}).status_code, 403)
            with patch("django.core.signing.time.time", return_value=100):
                expired = add_token(self.player, 99)
            with patch("django.core.signing.time.time", return_value=100 + ADD_TOKEN_MAX_AGE + 1):
                expired_response = browser.post(url, {"token": expired}, HTTP_X_CSRFTOKEN=csrf)
                self.assertEqual(expired_response.status_code, 403)
                self.assertEqual(expired_response.json()["code"], "token_expired")
            for token in (
                "", "bad", signed[:-1] + ("a" if signed[-1] != "a" else "b"), add_token(self.other, 99),
                add_token(self.player, 100), add_token(self.player, 99, RECOMMENDATION_SALT),
            ):
                self.assertEqual(browser.post(url, {"token": token}, HTTP_X_CSRFTOKEN=csrf).status_code, 403)
            for bad_id in (0, 2**63):
                invalid = reverse("add_upcoming_igdb_game", args=[bad_id])
                self.assertEqual(browser.post(invalid, {"token": signed}, HTTP_X_CSRFTOKEN=csrf).status_code, 400)
            fetch.assert_not_called()
        self.assertFalse(Game.objects.exists())

    def test_external_add_uses_verified_import_once_and_repeated_add_keeps_status_and_date(self):
        self.provide(upcoming_game(99, "External Game", release()))
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.player)
        csrf = browser.get(reverse("upcoming")).cookies["csrftoken"].value
        card = browser.get(self.url).json()["items"][0]
        request = {"token": card["library_action"]["token"]}
        url = card["library_action"]["url"]
        with patch("games.services.game_import.get_game_by_id", return_value={"id": 99, "name": "Verified Game"}) as fetch:
            first = browser.post(url, request, HTTP_X_CSRFTOKEN=csrf)
            self.assertEqual(first.status_code, 200)
            self.assertTrue(first.json()["created"])
            self.assertEqual(first.json()["library_status"], "plan_to_play")
            entry = LibraryEntry.objects.get(game_id=first.json()["game_id"], user=self.player)
            prior = entry.added_at
            self.assertTrue(timezone.is_aware(prior))
            LibraryEntry.objects.filter(pk=entry.pk).update(status="completed")
            second = browser.post(url, request, HTTP_X_CSRFTOKEN=csrf)
            self.assertFalse(second.json()["created"])
            self.assertEqual(second.json()["library_status"], "completed")
            entry.refresh_from_db()
            self.assertEqual(entry.added_at, prior)
            self.assertEqual(Game.objects.count(), 1)
            self.assertEqual(LibraryEntry.objects.count(), 1)
            fetch.assert_called_once_with(99)

    def test_authenticated_details_import_uses_existing_protected_route_without_adding_to_library(self):
        self.provide(upcoming_game(99, "External Game", release()))
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.player)
        csrf = browser.get(reverse("upcoming")).cookies["csrftoken"].value
        action = browser.get(self.url).json()["items"][0]["details_action"]
        self.assertEqual(action["method"], "POST")
        with patch("games.services.game_import.get_game_by_id", return_value={"id": 99, "name": "Verified Game"}) as fetch:
            self.assertEqual(browser.post(action["url"]).status_code, 403)
            fetch.assert_not_called()
            self.assertFalse(Game.objects.exists())
            response = browser.post(action["url"], HTTP_X_CSRFTOKEN=csrf)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["url"], reverse("game_detail", args=[Game.objects.get(igdb_id=99).pk]))
            fetch.assert_called_once_with(99)
        self.assertFalse(LibraryEntry.objects.exists())

    def test_external_add_reports_missing_and_provider_error(self):
        self.client.force_login(self.player)
        data = {"token": add_token(self.player, 99)}
        url = reverse("add_upcoming_igdb_game", args=[99])
        with patch("games.services.game_import.get_game_by_id", return_value=None) as fetch:
            self.assertEqual(self.client.post(url, data).status_code, 404)
            fetch.side_effect = Timeout("private provider detail")
            response = self.client.post(url, data)
            self.assertEqual(response.status_code, 503)
            self.assertNotContains(response, "private provider detail", status_code=503)
        self.assertFalse(Game.objects.exists())


class ConcurrentUpcomingAddTests(TransactionTestCase):
    def test_simultaneous_external_actions_share_one_game_and_one_library_entry(self):
        player = get_user_model().objects.create_user("upcoming-concurrent")
        token = add_token(player, 300)
        url = reverse("add_upcoming_igdb_game", args=[300])
        ready = Barrier(2)

        def fetch(igdb_id):
            ready.wait(timeout=5)
            return {"title": "Concurrent Game", "release_year": 2027}

        def add():
            try:
                request = RequestFactory().post(url, {"token": token})
                request.user = player
                response = add_upcoming_igdb_game(request, 300)
                return response.status_code, b'"created": true' in response.content
            finally:
                connections.close_all()

        with patch("games.services.library_entries.fetch_igdb_game_defaults", side_effect=fetch):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(add) for _ in range(2)]
                self.assertCountEqual([future.result(timeout=10) for future in futures], [(200, True), (200, False)])
        self.assertEqual(Game.objects.filter(igdb_id=300).count(), 1)
        self.assertEqual(LibraryEntry.objects.filter(user=player).count(), 1)
