from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from requests import Timeout

from games.models import Game, LibraryEntry
from games.services.upcoming_catalog import FRESH_SECONDS, PAGE_SIZE
from games.services.upcoming_games import GAME_BATCH_SIZE, UpcomingCatalog

from .test_upcoming_games import LOOKUPS, MAC, PC, TODAY, game, release
from .test_upcoming_views import NOW


def announced(pk, **kwargs):
    kwargs.setdefault("websites", [{"url": f"https://store.steampowered.com/app/{1000 + pk}/"}])
    kwargs.setdefault("genres", [{"name": "Puzzle"}])
    return game(pk, release(None, precision="TBD"), **kwargs)


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                                      "LOCATION": "announced-tests"}})
class AnnouncedGamesTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("upcoming_data")
        self.now = NOW
        self.enterContext(patch("games.services.upcoming_catalog.timezone.now", side_effect=lambda: self.now))
        self.enterContext(patch("games.services.upcoming_catalog.load_igdb_lookups", return_value=LOOKUPS))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP")))
        self.query = self.enterContext(patch("games.services.upcoming_games.query_igdb"))

    def read(self, **params):
        response = self.client.get(self.url, {"mode": "announced", **params})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_only_explicit_tbd_with_public_evidence_and_no_conflicting_dates(self):
        official = {"type": {"type": "Official"}, "trusted": True, "url": "https://studio.example/game"}
        valid = announced(1)
        bad = announced(3)
        self.query.return_value = [
            valid, valid, announced(2, websites=[official]), announced(4, websites=[]),
            announced(5, websites=[dict(official, trusted=False)]), announced(6, first_release_date=0),
            announced(7, websites=[{"url": "https://store.steampowered.com.invalid/app/12/"}]),
            announced(8, websites=[dict(official, url="javascript:invalid")]),
            announced(9, game_type="DLC"), announced(10, game_status=999),
            {**bad, "release_dates": []},
            *[announced(11 + i, status=status) for i, status in enumerate(LOOKUPS.game_statuses.values())],
            announced(18), announced(19, websites=announced(18)["websites"]),
            *[{**announced(20 + i), "release_dates": [entry]} for i, entry in enumerate((
                release(None, precision="TBD", region="japan"),
                release(None, precision="TBD", status=None),
                release(None, precision="TBD", y=2027), release(None, precision="TBD", status="Early Access"),
                {}, None,
            ))],
            *[{**announced(30 + i), "release_dates": [*bad["release_dates"], entry]} for i, entry in enumerate((
                release(platform=MAC), release(precision="YYYYMM"), release(None, precision="TBD", status="Cancelled"),
            ))],
        ]
        data = self.read()
        self.assertEqual([item["igdb_id"] for item in data["items"]], [1, 2])
        first = data["items"][0]
        self.assertEqual(first["release"]["precision"], "TBD")
        for field in ("start", "end", "countdown_days"):
            self.assertIsNone(first["release"][field])
        self.assertIn("mode%3Dannounced", first["library_action"]["url"])
        self.assertFalse(Game.objects.exists())
        self.query.assert_called_once()
        endpoint, body = self.query.call_args.args
        self.assertEqual(endpoint, "games")
        for term in ("first_release_date = null", "release_dates.date_format = 27", "release_dates.status = 56",
                     "websites.type.type", f"limit {GAME_BATCH_SIZE};"):
            self.assertIn(term, body)

    def test_bounded_filtered_pages_reuse_snapshot_and_no_per_game_queries(self):
        self.query.return_value = [announced(pk, title=f"Game {pk:03}") for pk in range(1, GAME_BATCH_SIZE + 2)]
        with CaptureQueriesContext(connection) as many:
            data = self.read()
        self.assertEqual(data["total"], GAME_BATCH_SIZE)
        self.assertTrue(data["limited"])
        self.assertEqual(len(data["items"]), PAGE_SIZE)
        next_page = self.read(page=2, version=data["catalog_version"])
        self.assertEqual(next_page["items"][0]["igdb_id"], PAGE_SIZE + 1)
        with CaptureQueriesContext(connection) as one:
            selected = self.read(genre="puzzle", q="Game 013", platform=PC[0])
        self.assertEqual(len(one), len(many))
        self.assertEqual(selected["total"], 1)
        self.assertEqual(self.read(platform=MAC[0])["status"], "empty")
        self.assertEqual(self.read(sort="title_desc")["items"][0]["igdb_id"], GAME_BATCH_SIZE)
        self.query.assert_called_once()
        self.assertEqual(self.client.get(self.url, {"version": data["catalog_version"]}).status_code, 409)

    def test_shell_default_catalog_and_offline_demo_never_request_announcements(self):
        shell = self.client.get(reverse("upcoming"), {"mode": "announced"})
        self.assertContains(shell, 'data-mode="announced"')
        self.assertNotContains(shell, 'name="period"')
        for key, value in (("sort", "date_desc"), ("period", "later"), ("month", "2027-01")):
            self.assertEqual(self.client.get(self.url, {"mode": "announced", key: value}).status_code, 400)
        with patch("games.upcoming_views.demo_runtime", return_value=object()):
            self.assertEqual(self.read()["status"], "offline_demo")
        with patch("games.services.upcoming_catalog.fetch_upcoming_games", return_value=UpcomingCatalog(TODAY, (), (), ())), \
                patch("games.services.upcoming_catalog.load_steam_popularity_type", return_value=1), \
                patch("games.services.upcoming_catalog.fetch_steam_popularity", return_value={}):
            self.assertEqual(self.client.get(self.url).json()["status"], "empty")
        self.query.assert_not_called()

    def test_conflicting_rows_fail_closed_with_backoff(self):
        self.query.return_value = [announced(1), announced(1, status="Cancelled")]
        for _ in range(2):
            response = self.client.get(self.url, {"mode": "announced"})
            self.assertEqual(response.status_code, 503)
            self.assertGreater(int(response["Retry-After"]), 0)
        self.query.assert_called_once()

    def test_stale_data_is_marked_and_reused_on_provider_failure(self):
        self.query.return_value = [announced(1)]
        first = self.read()
        self.now += timedelta(seconds=FRESH_SECONDS)
        self.query.side_effect = Timeout("provider detail")
        for _ in range(2):
            stale = self.read()
            self.assertEqual(stale["cache"]["freshness"], "stale")
            self.assertEqual(stale["catalog_version"], first["catalog_version"])
        self.assertEqual(self.query.call_count, 2)

    def test_signed_import_is_owner_bound_idempotent_and_preserves_unknown_year(self):
        self.query.return_value = [announced(17)]
        owner = get_user_model().objects.create_user("viewer")
        self.client.force_login(owner)
        action = self.read()["items"][0]["library_action"]
        url, data = action["url"], {"token": action["token"]}
        other = Client()
        other.force_login(get_user_model().objects.create_user("other"))
        self.assertEqual(other.post(url, data).status_code, 403)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(owner)
        self.assertEqual(csrf.post(url, data).status_code, 403)
        self.assertFalse(Game.objects.exists())
        with patch("games.services.game_import.get_game_by_id", return_value=announced(17)) as fetch:
            self.assertTrue(self.client.post(url, data).json()["created"])
            self.assertFalse(self.client.post(url, data).json()["created"])
            fetch.assert_called_once_with(17)
        entry = LibraryEntry.objects.get(user=owner)
        self.assertEqual(entry.status, "plan_to_play")
        self.assertEqual(entry.game.release_year, 0)
        self.assertEqual(self.read()["items"][0]["library_status"], "plan_to_play")
        self.assertContains(self.client.get(reverse("games_list")), "<p><strong>Released:</strong> Unknown</p>", html=True)
        detail = self.client.get(reverse("game_detail", args=[entry.game_id]))
        self.assertContains(detail, "<div><dt>Release year</dt><dd>Unknown</dd></div>", html=True)
