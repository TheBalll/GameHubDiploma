from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
import re
from threading import Event
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from requests import HTTPError, Response, Timeout

from games.services.upcoming_catalog import (
    CATALOG_KEY,
    CatalogChanged,
    CatalogUnavailable,
    get_cached_catalog,
    select_catalog,
)
from games.services.upcoming_games import GAME_BATCH_SIZE, LOOKUP_QUERIES, UpcomingCatalog, fetch_upcoming_games, load_igdb_lookups
from games.services.upcoming_popscore import fetch_steam_popularity, load_steam_popularity_type

from .test_upcoming_games import LOOKUPS, TODAY, game, release
from .test_upcoming_popscore import popularity_type, primitive


def http_error(status, retry_after=None):
    response = Response()
    response.status_code = status
    if retry_after is not None:
        response.headers["Retry-After"] = retry_after
    return HTTPError(response=response)


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                                      "LOCATION": "upcoming-cache-tests"}})
class UpcomingCacheTests(SimpleTestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 29, 23, 59, tzinfo=UTC)
        cache.clear()
        self.addCleanup(cache.clear)
        self.start_patch("games.services.upcoming_catalog.timezone.now", side_effect=lambda: self.now)
        self.start_patch("django.core.cache.backends.locmem.time.time", side_effect=lambda: self.now.timestamp())
        self.references = self.start_patch("games.services.upcoming_catalog.load_igdb_lookups", return_value=LOOKUPS)
        self.fetch = self.start_patch(
            "games.services.upcoming_catalog.fetch_upcoming_games",
            return_value=UpcomingCatalog(TODAY, (), (), ()),
        )
        self.popularity_type = self.start_patch(
            "games.services.upcoming_catalog.load_steam_popularity_type", return_value=84,
        )
        self.popularity = self.start_patch(
            "games.services.upcoming_catalog.fetch_steam_popularity", return_value={},
        )
        self.start_patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP request"))

    def start_patch(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_cache_miss_then_hit_with_a_successful_empty_catalog(self):
        first = get_cached_catalog()
        second = get_cached_catalog()
        self.assertEqual(first, second)
        self.assertEqual(first.freshness, "fresh")
        self.assertEqual(first.snapshot.catalog.next_12_months, ())
        self.fetch.assert_called_once_with(LOOKUPS, today=TODAY, popular_ids={})
        self.references.assert_called_once()
        self.popularity.assert_called_once_with(84)

    def test_popscore_timeout_and_rate_limit_leave_igdb_available_and_retry_independently(self):
        self.popularity.side_effect = Timeout
        first = get_cached_catalog()
        self.assertEqual(first.snapshot.scores, {})
        self.now += timedelta(minutes=14)
        self.assertEqual(get_cached_catalog().snapshot, first.snapshot)
        self.popularity.assert_called_once()
        self.now += timedelta(minutes=1)
        self.popularity.side_effect = http_error(429, "90")
        self.assertEqual(get_cached_catalog().snapshot, first.snapshot)
        self.now += timedelta(seconds=89)
        get_cached_catalog()
        self.assertEqual(self.popularity.call_count, 2)
        self.now += timedelta(seconds=1)
        self.popularity.side_effect = None
        self.popularity.return_value = {11: 0.75}
        restored = get_cached_catalog()
        self.assertEqual(restored.snapshot.scores, {11: 0.75})
        self.assertNotEqual(restored.version, first.version)
        self.assertEqual(self.popularity.call_count, 3)
        self.fetch.assert_called_once()

    def test_popscore_recovers_independently_and_keeps_last_valid_values_until_expiry(self):
        self.popularity.return_value = {11: 1.5}
        first = get_cached_catalog()
        self.now += timedelta(hours=23, minutes=30)
        dates = get_cached_catalog()
        self.assertNotEqual(first.version, dates.version)
        self.popularity.assert_called_once()
        self.now += timedelta(minutes=30)
        self.assertEqual(get_cached_catalog(version=dates.version).snapshot, dates.snapshot)
        self.popularity.assert_called_once()
        self.popularity.side_effect = ValueError("invalid data")
        self.assertEqual(get_cached_catalog().snapshot, dates.snapshot)
        self.assertEqual(self.fetch.call_count, 2)
        self.now += timedelta(minutes=15)
        self.popularity.side_effect = None
        self.popularity.return_value = {21: 2}
        recovered = get_cached_catalog()
        self.assertNotEqual(recovered.version, dates.version)
        self.assertEqual(recovered.snapshot.fetched_at, dates.snapshot.fetched_at)
        self.assertEqual(recovered.snapshot.scores, {21: 2})
        self.assertEqual(self.fetch.call_count, 2)
        self.now += timedelta(days=3)
        self.popularity.side_effect = Timeout
        self.assertEqual(get_cached_catalog().snapshot.scores, {})

    def test_api_call_counts_for_cold_dates_only_popularity_only_and_combined_refreshes(self):
        requests = []
        score = 0.25
        self.references.side_effect = load_igdb_lookups
        self.fetch.side_effect = fetch_upcoming_games
        self.popularity_type.side_effect = load_steam_popularity_type
        self.popularity.side_effect = fetch_steam_popularity

        def provider(endpoint, query):
            requests.append(endpoint)
            if endpoint == "popularity_types":
                return [popularity_type(84)]
            if endpoint == "popularity_primitives":
                return [primitive(1, score)]
            if endpoint == "games":
                ids = re.search(r"where id = \(([^)]+)\)", query)[1]
                return [game(int(pk), release(self.now.date() + timedelta(days=10))) for pk in ids.split(",")]
            if 'query date_formats "date_formats"' in query:
                return [
                    {"name": name, "result": [{"id": pk, field: label} for pk, label in getattr(LOOKUPS, name).items()]}
                    for name, field, _ in LOOKUP_QUERIES
                ]
            return [
                {"name": name, "result": [{"game": pk} for pk in range(1, GAME_BATCH_SIZE + 2)]
                 if name == "near_exact" else []}
                for name in re.findall(r'query release_dates "(\w+)"', query)
            ]

        with (
            patch("games.services.upcoming_games.query_igdb", side_effect=provider),
            patch("games.services.upcoming_popscore.query_igdb", side_effect=provider),
        ):
            initial = get_cached_catalog()
            self.assertEqual(requests, ["popularity_types", "popularity_primitives", "multiquery", "multiquery", "games", "games"])
            requests.clear()
            self.assertEqual(get_cached_catalog(), initial)
            self.assertEqual(select_catalog(initial, preview=True).items, select_catalog(initial).items)
            self.assertEqual(requests, [])

            self.now += timedelta(hours=23, minutes=30)
            dates = get_cached_catalog()
            self.assertEqual(requests, ["multiquery", "games", "games"])
            requests.clear()

            self.now += timedelta(minutes=30)
            score = 0.5
            self.assertEqual(get_cached_catalog(version=dates.version).snapshot, dates.snapshot)
            self.assertEqual(requests, [])
            popularity = get_cached_catalog()
            self.assertEqual(requests, ["popularity_primitives"])
            self.assertEqual(popularity.snapshot.catalog, dates.snapshot.catalog)
            self.assertNotEqual(popularity.version, dates.version)
            requests.clear()

            self.now += timedelta(days=1)
            get_cached_catalog()
            self.assertEqual(requests, ["popularity_primitives", "multiquery", "games", "games"])

    def test_catalog_refresh_and_expiration_use_the_fetched_time(self):
        first = get_cached_catalog()
        self.now += timedelta(seconds=3599)
        self.assertEqual(first.snapshot.identifier, get_cached_catalog().snapshot.identifier)
        self.now += timedelta(seconds=1)
        second = get_cached_catalog()
        self.assertNotEqual(first.snapshot.identifier, second.snapshot.identifier)
        self.fetch.side_effect = Timeout("provider detail")
        self.now += timedelta(hours=23, minutes=59, seconds=59)
        self.assertEqual(get_cached_catalog().freshness, "stale")
        self.now += timedelta(seconds=1)
        with self.assertRaises(CatalogUnavailable):
            get_cached_catalog()
        self.assertIsNone(cache.get(CATALOG_KEY))

    def test_reference_tables_expire_independently_after_seven_days(self):
        get_cached_catalog()
        self.now += timedelta(days=7, seconds=-1)
        get_cached_catalog()
        self.references.assert_called_once()
        self.now += timedelta(seconds=1, hours=1)
        get_cached_catalog()
        self.assertEqual(self.references.call_count, 2)

    def test_timeout_with_no_catalog_backs_off_for_sixty_seconds(self):
        self.fetch.side_effect = Timeout("private provider response")
        for _ in range(2):
            with self.assertRaises(CatalogUnavailable) as unavailable:
                get_cached_catalog()
            self.assertEqual(unavailable.exception.retry_after, 60)
        self.fetch.assert_called_once()
        self.now += timedelta(seconds=60)
        self.fetch.side_effect = None
        self.assertEqual(get_cached_catalog().freshness, "fresh")
        self.assertEqual(self.fetch.call_count, 2)

    def test_rate_limit_obeys_seconds_http_date_and_missing_header(self):
        for kind, delay in (("seconds", 90), ("date", 120), ("missing", 60)):
            with self.subTest(kind=kind):
                cache.clear()
                self.fetch.reset_mock(side_effect=True)
                original = get_cached_catalog()
                self.now += timedelta(hours=1)
                header = {
                    "seconds": str(delay),
                    "date": format_datetime(self.now + timedelta(seconds=delay), usegmt=True),
                    "missing": None,
                }[kind]
                self.fetch.side_effect = http_error(429, header)
                self.assertEqual(get_cached_catalog().freshness, "stale")
                self.now += timedelta(seconds=delay - 1)
                self.assertEqual(get_cached_catalog().snapshot, original.snapshot)
                self.assertEqual(self.fetch.call_count, 2)
                self.now += timedelta(seconds=1)
                self.fetch.side_effect = None
                self.assertNotEqual(get_cached_catalog().snapshot, original.snapshot)
                self.assertEqual(self.fetch.call_count, 3)

    def test_invalid_and_incomplete_catalogs_preserve_the_previous_snapshot(self):
        initial = get_cached_catalog().snapshot
        self.now += timedelta(hours=1)
        for error in (http_error(502), ValueError("malformed"), TypeError("invalid shape")):
            self.fetch.side_effect = error
            stale = get_cached_catalog()
            self.assertEqual(stale.snapshot, initial)
            self.assertEqual(stale.freshness, "stale")
            self.now += timedelta(seconds=60)
        self.fetch.side_effect = None
        self.fetch.return_value = UpcomingCatalog(TODAY, (), (), (), complete=False)
        self.assertEqual(get_cached_catalog().snapshot, initial)

    def test_missing_lookups_fail_before_catalog_queries(self):
        self.references.side_effect = ValueError("Incomplete IGDB lookup")
        with self.assertRaises(CatalogUnavailable):
            get_cached_catalog()
        self.fetch.assert_not_called()
        with self.assertRaises(CatalogUnavailable):
            get_cached_catalog()
        self.references.assert_called_once()

    def test_missing_batch_rows_and_failed_second_batch_keep_the_catalog(self):
        initial = get_cached_catalog().snapshot
        self.now += timedelta(hours=1)
        self.fetch.side_effect = fetch_upcoming_games

        def provider(endpoint, query):
            if endpoint == "multiquery":
                return [
                    {"name": name, "result": [{"game": pk} for pk in range(1, GAME_BATCH_SIZE + 2)]
                     if name == "near_exact" else []}
                    for name in re.findall(r'query release_dates "(\w+)"', query)
                ]
            if f"limit {GAME_BATCH_SIZE};" in query:
                return [game(pk, release()) for pk in range(1, GAME_BATCH_SIZE + 1)]
            if failed_batch:
                raise http_error(503)
            return []

        for failed_batch in (False, True):
            with self.subTest(failed_batch=failed_batch), patch(
                "games.services.upcoming_games.query_igdb", side_effect=provider,
            ) as query:
                self.assertEqual(get_cached_catalog().snapshot, initial)
                self.assertEqual([call.args[0] for call in query.call_args_list], ["multiquery", "games", "games"])
            self.now += timedelta(seconds=60)

    def test_one_refresh_runs_at_a_time_while_readers_get_stale_data(self):
        initial = get_cached_catalog().snapshot
        self.now += timedelta(hours=1)
        started, finish = Event(), Event()

        def refresh(*args, **kwargs):
            started.set()
            self.assertTrue(finish.wait(5))
            return UpcomingCatalog(TODAY, (), (), ())

        self.fetch.side_effect = refresh
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(get_cached_catalog)
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(get_cached_catalog().snapshot, initial)
                self.assertEqual(self.fetch.call_count, 2)
            finally:
                finish.set()
            self.assertNotEqual(worker.result(timeout=5).snapshot, initial)

    def test_cold_concurrent_request_can_retry_without_starting_a_second_refresh(self):
        started, finish = Event(), Event()

        def refresh(*args, **kwargs):
            started.set()
            self.assertTrue(finish.wait(5))
            return UpcomingCatalog(TODAY, (), (), ())

        self.fetch.side_effect = refresh
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(get_cached_catalog)
            try:
                self.assertTrue(started.wait(5))
                with self.assertRaises(CatalogUnavailable) as unavailable:
                    get_cached_catalog()
                self.assertEqual(unavailable.exception.retry_after, 1)
                self.fetch.assert_called_once()
            finally:
                finish.set()
            self.assertEqual(worker.result(timeout=5).freshness, "fresh")

    def test_pinned_reads_do_not_refresh_and_can_expire(self):
        first = get_cached_catalog()
        self.now += timedelta(days=1)
        with self.assertRaises(CatalogChanged):
            get_cached_catalog(version=first.version)
        self.fetch.assert_called_once()

    def test_new_utc_day_prunes_dates_and_recalculates_countdown_without_refresh(self):
        november = release(TODAY.replace(day=1), precision="YYYYMM")
        rows = [
            game(1, release(TODAY + timedelta(days=1))), game(2, release(TODAY + timedelta(days=4))),
            game(3, november),
        ]

        def provider(endpoint, query):
            if endpoint == "games":
                return rows
            return [
                {"name": name, "result": [{"game": pk} for pk in range(1, 4)] if name == "near_exact" else []}
                for name in re.findall(r'query release_dates "(\w+)"', query)
            ]

        with patch("games.services.upcoming_games.query_igdb", side_effect=provider) as query:
            self.fetch.side_effect = fetch_upcoming_games
            first = get_cached_catalog()
            self.now += timedelta(minutes=1)
            second = get_cached_catalog()
            self.assertNotEqual(first.version, second.version)
            self.assertEqual(first.snapshot, second.snapshot)
            with self.assertRaises(CatalogChanged):
                get_cached_catalog(version=first.version)
            after_midnight = select_catalog(second).items
            self.assertEqual([item.igdb_id for item in after_midnight], [3, 2])
            self.assertIsNone(after_midnight[0].primary_release.countdown_days)
            self.assertEqual(after_midnight[1].primary_release.countdown_days, 3)
            self.now += timedelta(hours=1)
            get_cached_catalog()
            self.now += timedelta(hours=23)
            self.fetch.side_effect = Timeout
            self.assertEqual([item.igdb_id for item in select_catalog(get_cached_catalog()).items], [2])
            self.assertEqual(query.call_count, 4)
