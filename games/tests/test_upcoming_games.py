import re
from datetime import UTC, date, datetime, time
from unittest.mock import patch

from django.test import SimpleTestCase
from requests import HTTPError, Response

from games.services.igdb import igdb_cover_url
from games.services.upcoming_games import (
    GAME_BATCH_COUNT,
    GAME_BATCH_SIZE,
    LATER_GAME_LIMIT,
    NEAR_GAME_LIMIT,
    POPULAR_CANDIDATE_LIMIT,
    RELEASE_QUERY_LIMIT,
    IgdbLookups,
    fetch_upcoming_games,
    load_igdb_lookups,
    normalize_release_window,
)


TODAY = date(2026, 11, 29)
FUTURE = date(2026, 12, 4)
PAST = date(2026, 10, 3)
PC = (6, "Windows")
MAC = (14, "Mac")
SWITCH = (130, "Nintendo Switch")
LOOKUPS = IgdbLookups(
    date_formats={
        0: "YYYYMMDD", 21: "YYYYMM", 22: "YYYY",
        23: "YYYYQ1", 24: "YYYYQ2", 25: "YYYYQ3", 26: "YYYYQ4", 27: "TBD",
    },
    release_date_regions={41: "europe", 48: "worldwide", 45: "japan"},
    release_date_statuses={
        51: "Alpha", 52: "Beta", 53: "Early Access", 54: "Offline", 55: "Cancelled",
        56: "Full Release", 57: "Advanced Access", 58: "Digital Compatibility Release",
        59: "Next-Gen Optimization Patch Release",
    },
    game_types={
        0: "Main Game", 61: "DLC", 62: "Expansion", 63: "Bundle",
        68: "Remake", 69: "Remaster", 71: "Port",
    },
    game_statuses={0: "Released", 72: "Alpha", 73: "Beta", 74: "Early Access", 76: "Cancelled", 77: "Rumored"},
)


def _key(table, label):
    return next(key for key, value in table.items() if value == label)


def _timestamp(day):
    return int(datetime.combine(day, time.min, UTC).timestamp())


def release(day=FUTURE, *, precision="YYYYMMDD", platform=PC, region="worldwide", status="Full Release", **fields):
    row = {
        "platform": {"id": platform[0], "name": platform[1]},
        "release_region": _key(LOOKUPS.release_date_regions, region),
        "date_format": _key(LOOKUPS.date_formats, precision),
    }
    if day is not None:
        row.update(date=_timestamp(day), y=day.year, m=day.month)
    if status is not None:
        row["status"] = _key(LOOKUPS.release_date_statuses, status)
    return {**row, **fields}


def game(game_id, *releases, title=None, game_type="Main Game", status=None, **fields):
    row = {
        "id": game_id,
        "name": title or f"Game {game_id}",
        "slug": f"game--{game_id}",
        "game_type": _key(LOOKUPS.game_types, game_type),
        "release_dates": list(releases),
    }
    if status is not None:
        row["game_status"] = _key(LOOKUPS.game_statuses, status)
    return {**row, **fields}


class ReleaseWindowTests(SimpleTestCase):
    def test_exact_day_uses_utc_even_when_timestamp_is_not_midnight(self):
        row = release(date=_timestamp(FUTURE) + 23 * 3600)
        window = normalize_release_window(row, LOOKUPS)
        self.assertEqual(window.precision, "YYYYMMDD")
        self.assertEqual((window.start, window.end), (FUTURE, FUTURE))
        self.assertEqual(window.display_date, "December 4, 2026")

    def test_current_month_and_quarters_and_year_have_starts_and_ends(self):
        windows = [
            ("YYYYMM", date(2026, 11, 1), date(2026, 11, 1), date(2026, 11, 30), "November 2026"),
            ("YYYYQ1", date(2026, 3, 31), date(2026, 1, 1), date(2026, 3, 31), "Q1 2026"),
            ("YYYYQ2", date(2026, 6, 30), date(2026, 4, 1), date(2026, 6, 30), "Q2 2026"),
            ("YYYYQ3", date(2026, 9, 30), date(2026, 7, 1), date(2026, 9, 30), "Q3 2026"),
            ("YYYYQ4", date(2026, 12, 31), date(2026, 10, 1), date(2026, 12, 31), "Q4 2026"),
            ("YYYY", date(2026, 12, 31), date(2026, 1, 1), date(2026, 12, 31), "2026"),
        ]
        for precision, timestamp_day, start, end, label in windows:
            with self.subTest(precision=precision):
                window = normalize_release_window(release(timestamp_day, precision=precision), LOOKUPS)
                self.assertEqual((window.start, window.end, window.display_date), (start, end, label))

    def test_leap_month_and_year_work_without_coarse_timestamps(self):
        leap_month = normalize_release_window(release(None, precision="YYYYMM", y=2028, m=2), LOOKUPS)
        self.assertEqual(leap_month.end, date(2028, 2, 29))
        leap_year = normalize_release_window(release(None, precision="YYYY", y=2028), LOOKUPS)
        self.assertEqual(leap_year.end, date(2028, 12, 31))
        short_month = normalize_release_window(release(None, precision="YYYYMM", y=2027, m=2), LOOKUPS)
        self.assertEqual(short_month.end, date(2027, 2, 28))

    def test_tbd_has_no_period_and_recognizes_an_expanded_reference(self):
        row = release(None, precision="TBD")
        row["date_format"] = {"id": 27, "format": "TBD"}
        window = normalize_release_window(row, LOOKUPS)
        self.assertEqual((window.precision, window.start, window.end), ("TBD", None, None))

    def test_rejects_missing_invalid_and_contradictory_values(self):
        cases = (
            None, {}, release(None), release(date=True), release(date=10**25), release(m=2),
            release(date_format=False), release(date_format=500), release(y="2026"),
            release(None, precision="YYYYMM", y=2026), release(None, precision="YYYYMM", y=2026, m=13),
            release(precision="YYYYQ2"), release(None, precision="YYYYQ2", y=2026, m=9),
            release(None, precision="YYYYMM", y=2026, m=2, d=30),
            release(None, precision="YYYY", y=10000), release(FUTURE, precision="TBD"),
        )
        for row in cases:
            with self.subTest(row=row):
                self.assertIsNone(normalize_release_window(row, LOOKUPS))


class UpcomingCatalogTests(SimpleTestCase):
    def setUp(self):
        guard = patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected external HTTP request"))
        self.addCleanup(guard.stop)
        self.transport = guard.start()
        transport = patch("games.services.upcoming_games.query_igdb")
        self.addCleanup(transport.stop)
        self.query = transport.start()

    def tearDown(self):
        self.transport.assert_not_called()

    def mock_catalog(self, games, lanes=None):
        by_id = {row["id"]: row for row in games}
        if lanes is None:
            lanes = {"near_exact": [{"game": game_id} for game_id in by_id]}

        def respond(endpoint, body):
            if endpoint == "multiquery":
                if 'query date_formats "date_formats"' in body:
                    return [
                        {"name": name, "result": [{"id": key, field: label} for key, label in table.items()]}
                        for name, field, table in (
                            ("date_formats", "format", LOOKUPS.date_formats),
                            ("release_date_regions", "region", LOOKUPS.release_date_regions),
                            ("release_date_statuses", "name", LOOKUPS.release_date_statuses),
                            ("game_types", "type", LOOKUPS.game_types),
                            ("game_statuses", "status", LOOKUPS.game_statuses),
                        )
                    ]
                return [
                    {"name": name, "result": lanes.get(name, [])}
                    for name in reversed(re.findall(r'query release_dates "(\w+)"', body))
                ]
            if endpoint != "games":
                self.fail(f"Unexpected endpoint: {endpoint}")
            ids = re.search(r"where id = \(([^)]+)\)", body)[1]
            return [by_id[game_id] for game_id in reversed(list(map(int, ids.split(",")))) if game_id in by_id]

        self.query.side_effect = respond

    def catalog(self, *games, today=TODAY):
        self.mock_catalog(games)
        return fetch_upcoming_games(LOOKUPS, today=today)

    def test_public_catalog_has_no_database_queries(self):
        # SimpleTestCase prohibits database access for the entire call.
        self.assertEqual(self.databases, set())
        result = self.catalog(game(1, release()))
        self.assertEqual(result.next_12_months[0].igdb_id, 1)

    def test_uses_dynamic_reference_ids_and_zero_is_a_valid_game_type_and_format(self):
        self.mock_catalog([game(1, release())])
        result = fetch_upcoming_games(today=TODAY)
        self.assertEqual(result.next_12_months[0].primary_release.countdown_days, 5)
        self.assertEqual(self.query.call_count, 3)
        lookup_query = self.query.call_args_list[0].args[1]
        self.assertIn("query release_date_regions", lookup_query)
        discovery = self.query.call_args_list[1].args[1]
        self.assertIn("date_format = 0", discovery)
        self.assertIn("release_region = (41,48)", discovery)
        self.assertIn("game.game_type = (0,68,69,71)", discovery)
        self.assertIn("game.game_status != (76,77)", discovery)
        self.assertIn("status = 56", discovery)
        for legacy in ("category", "game.category", "game.status", " & region = "):
            self.assertNotIn(legacy, discovery)

    def test_rejects_an_incomplete_reference_lookup(self):
        self.query.return_value = [{"name": "date_formats", "result": []}]
        with self.assertRaisesRegex(ValueError, "Incomplete IGDB"):
            load_igdb_lookups()
        self.query.assert_called_once()

    def test_omits_today_and_expired_records_and_keeps_current_coarse_windows(self):
        self.mock_catalog([
            game(1, release(PAST)),
            game(2, release(TODAY)),
            game(3, release(FUTURE)),
            game(4, release(date(2026, 11, 1), precision="YYYYMM")),
            game(5, release(date(2026, 12, 31), precision="YYYYQ4")),
            game(6, release(date(2026, 12, 31), precision="YYYY")),
            game(7, release(date(2026, 10, 1), precision="YYYYMM")),
        ])
        result = fetch_upcoming_games(LOOKUPS, today=TODAY)
        records = {item.igdb_id: item.primary_release for item in result.next_12_months}
        self.assertEqual(set(records), {3, 4, 5, 6})
        self.assertEqual(records[3].countdown_days, 5)
        for game_id in (4, 5, 6):
            self.assertIsNone(records[game_id].countdown_days)
        discovery = self.query.call_args_list[0].args[1]
        self.assertIn('"near_exact"', discovery)
        self.assertIn('"near_coarse"', discovery)
        self.assertIn("y = 2026", discovery)
        self.assertIn("m = (11,12)", discovery)
        self.assertIn(f"date >= {_timestamp(date(2026, 11, 30))}", discovery)

    def test_coarse_period_is_visible_on_its_last_day(self):
        result = self.catalog(game(1, release(date(2026, 11, 1), precision="YYYYMM")), today=date(2026, 11, 30))
        self.assertEqual(len(result.next_12_months), 1)
        self.assertIsNone(result.next_12_months[0].primary_release.countdown_days)

    def test_tbd_is_not_in_the_dated_result_even_for_games_with_other_releases(self):
        tbd = release(None, precision="TBD", platform=MAC, status=None)
        result = self.catalog(game(1, tbd), game(2, tbd, release()))
        self.assertEqual([item.igdb_id for item in result.next_12_months], [2])
        self.assertEqual(len(result.next_12_months[0].releases), 1)

    def test_horizons_use_calendar_anniversaries_on_leap_day(self):
        today = date(2028, 2, 29)
        ending_near = date(2029, 2, 28)
        starting_later = date(2029, 3, 1)
        ending_later = date(2030, 2, 28)
        result = self.catalog(
            game(1, release(ending_near)), game(2, release(starting_later)),
            game(3, release(ending_later)), game(4, release(date(2030, 3, 1))),
            game(5, release(date(2029, 2, 1), precision="YYYYMM"), release(starting_later, platform=MAC)),
            today=today,
        )
        self.assertEqual({item.igdb_id for item in result.next_12_months}, {1, 5})
        self.assertEqual([item.igdb_id for item in result.later], [2, 3])
        self.assertEqual(len(result.next_12_months[0].releases), 2)

    def test_accepts_allowed_types_and_rejects_cancelled_rumored_and_invalid_games(self):
        result = self.catalog(
            game(1, release()), game(2, release(), game_type="Remake"),
            game(3, release(), game_type="Remaster"), game(4, release(), game_type="Port"),
            game(5, release(), game_type="DLC"), game(6, release(), game_type="Expansion"),
            game(7, release(), game_type="Bundle"), game(8, release(), status="Cancelled"),
            game(9, release(), status="Rumored"), game(10, release(), game_status=True),
            game(11, release(), game_type="DLC"),
            game(12, release(), name="   "), game(13, release_dates="invalid"),
        )
        self.assertEqual([item.igdb_id for item in result.next_12_months], [1, 2, 3, 4])

    def test_filters_release_status_and_keeps_unset_status_only_without_conflict(self):
        ignored_statuses = (
            "Cancelled", "Alpha", "Beta", "Early Access", "Advanced Access", "Offline",
            "Digital Compatibility Release", "Next-Gen Optimization Patch Release",
        )
        rows = [game(index, release(status=status)) for index, status in enumerate(ignored_statuses, 10)]
        result = self.catalog(
            *rows, game(1, release(status=None)),
            game(2, release(status=None), release(status="Early Access")),
            game(3, release(status=None) | {"status": True}), game(4, release(status=None), status="Alpha"),
            game(5, release(), status="Beta"),
        )
        self.assertEqual([item.igdb_id for item in result.next_12_months], [1, 5])
        self.assertIsNone(result.next_12_months[0].primary_release.status)

    def test_distinguishes_a_port_from_full_release_after_early_access(self):
        result = self.catalog(
            game(1, release(PAST), release(platform=SWITCH), status="Released"),
            game(2, release(PAST, status="Early Access"), release(), status="Early Access"),
            game(3, release(PAST), release(), status="Released"),
            game(4, release(PAST, status=None), release(), status="Released"),
            game(5, release(PAST), release(PAST, status="Cancelled"), release(platform=SWITCH)),
        )
        kinds = {item.igdb_id: item.primary_release.kind for item in result.next_12_months}
        self.assertEqual(kinds, {1: "port", 2: "full_release_after_early_access", 5: "release"})

    def test_cancelled_early_access_history_does_not_label_the_future_full_release(self):
        result = self.catalog(game(
            1, release(PAST, region="europe", status="Early Access"),
            release(PAST, region="europe", status="Cancelled"), release(region="europe"),
        ))
        self.assertEqual(result.next_12_months[0].primary_release.kind, "release")

    def test_european_cancellation_blocks_worldwide_early_access_label(self):
        result = self.catalog(game(
            1, release(PAST, status="Early Access"),
            release(PAST, region="europe", status="Cancelled"), release(region="europe"),
        ))
        self.assertEqual(result.next_12_months[0].primary_release.kind, "release")

    def test_missing_game_metadata_is_distinct_from_bounded_or_empty_discovery(self):
        self.mock_catalog([game(1, release())], {"near_exact": [{"game": 1}, {"game": 2}]})
        partial = fetch_upcoming_games(LOOKUPS, today=TODAY)
        self.assertFalse(partial.complete)
        self.assertFalse(partial.limited)
        self.assertEqual([item.igdb_id for item in partial.next_12_months], [1])
        self.assertTrue(self.catalog().complete)

    def test_prefers_europe_per_platform_and_falls_back_to_worldwide(self):
        europe_day = date(2026, 12, 8)
        rows = [
            release(), release(europe_day, region="europe"), release(platform=MAC),
            release(PAST, region="japan"), release(platform=SWITCH, region="japan"),
        ]
        item = self.catalog(game(1, *rows)).next_12_months[0]
        by_platform = {record.platform.id: record for record in item.releases}
        self.assertEqual(by_platform[PC[0]].region, "europe")
        self.assertEqual(by_platform[PC[0]].window.start, europe_day)
        self.assertEqual(by_platform[MAC[0]].region, "worldwide")
        self.assertEqual(set(by_platform), {PC[0], MAC[0]})
        self.assertEqual({platform.id for platform in item.platforms}, {PC[0], MAC[0]})
        self.assertFalse(any(
            row.platform.id == PC[0] and row.window.start <= FUTURE <= row.window.end
            for row in item.releases
        ))

    def test_european_cancellation_blocks_matching_fallback_and_not_a_distinct_window(self):
        eu_cancel = release(date(2026, 12, 1), region="europe", precision="YYYYMM", status="Cancelled")
        eu_cancel_tbd = release(None, region="europe", precision="TBD", status="Cancelled")
        later = date(2027, 1, 4)
        result = self.catalog(
            game(1, eu_cancel, release(), release(platform=MAC)),
            game(2, eu_cancel_tbd, release()),
            game(3, eu_cancel, release(later)),
            game(4, release(PAST, region="europe"), release(), status="Released"),
            game(5, release(PAST), release(region="europe"), status="Released"),
        )
        self.assertEqual([item.igdb_id for item in result.next_12_months], [1, 5, 3])
        self.assertEqual(result.next_12_months[0].primary_release.platform.id, MAC[0])
        self.assertEqual(result.next_12_months[1].primary_release.region, "europe")
        self.assertEqual(result.next_12_months[2].primary_release.window.start, later)

    def test_deduplicates_windows_and_withholds_countdown_for_competing_dates(self):
        results = self.catalog(
            game(1, release(status=None), release(), release(date(2026, 12, 1), precision="YYYYMM")),
            game(2, release(), release(date(2026, 12, 6)), release()),
        ).next_12_months
        self.assertEqual(len(results[0].releases), 1)
        self.assertEqual(results[0].primary_release.status, "Full Release")
        self.assertEqual(results[0].primary_release.countdown_days, 5)
        self.assertEqual(len(results[1].releases), 2)
        self.assertTrue(all(row.countdown_days is None for row in results[1].releases))

    def test_deterministic_order_and_distinct_ids_with_the_same_title(self):
        rows = [game(9, release(), title="Echo"), game(2, release(), title="Echo"),
                game(3, release(date(2026, 12, 6)), title="Alpha"), game(8, release(), title="alpha")]
        forward = self.catalog(*rows)
        backward = self.catalog(*reversed(rows))
        self.assertEqual(forward, backward)
        self.assertEqual([item.igdb_id for item in forward.next_12_months], [8, 2, 9, 3])

    def test_validates_links_and_covers_and_deduplicates_genres(self):
        results = self.catalog(
            game(1, release(), cover={"image_id": "abc_5"},
                 genres=[{"name": "Action"}, {"name": " Action "}, {"name": "Puzzle"}, None]),
            game(2, release(), slug="../bad", url="https://outside.invalid/game", cover={"image_id": "../bad"}),
            game(3, release()),
        ).next_12_months
        self.assertEqual(results[0].igdb_url, "https://www.igdb.com/games/game--1")
        self.assertEqual(results[0].cover_url, "https://images.igdb.com/igdb/image/upload/t_cover_big_2x/abc_5.jpg")
        self.assertEqual(igdb_cover_url("abc_5"), "https://images.igdb.com/igdb/image/upload/t_cover_big/abc_5.jpg")
        self.assertEqual(results[0].genres, ("Action", "Puzzle"))
        self.assertIsNone(results[1].igdb_url)
        self.assertIsNone(results[1].cover_url)
        self.assertIsNone(results[2].cover_url)

    def test_caps_unique_games_per_horizon_and_uses_at_most_two_metadata_batches(self):
        near = [game(game_id, release(), release(platform=MAC)) for game_id in range(1, NEAR_GAME_LIMIT + 11)]
        later = [game(game_id, release(date(2027, 12, 4))) for game_id in range(501, 501 + LATER_GAME_LIMIT + 7)]
        lanes = {
            "near_exact": [{"game": row["id"]} for row in near],
            "later_exact": [{"game": row["id"]} for row in later],
        }
        self.mock_catalog(near + later, lanes)
        result = fetch_upcoming_games(LOOKUPS, today=TODAY)
        self.assertEqual(len(result.next_12_months), NEAR_GAME_LIMIT)
        self.assertEqual(len(result.later), LATER_GAME_LIMIT)
        self.assertTrue(result.complete)
        self.assertEqual(result.limited_sources, ("next_12_months", "later"))
        self.assertEqual([call.args[0] for call in self.query.call_args_list], ["multiquery", "games", "games"])
        self.assertIn(f"limit {GAME_BATCH_SIZE};", self.query.call_args_list[1].args[1])
        self.assertIn(f"limit {len(near) + len(later) - GAME_BATCH_SIZE};", self.query.call_args_list[2].args[1])

    def test_reserves_igdb_slots_for_farther_quarters_in_the_same_multiquery(self):
        crowded = [game(pk, release()) for pk in range(1, RELEASE_QUERY_LIMIT + 1)]
        farther = game(501, release(date(2027, 10, 4)), artworks=[{"image_id": "artwork_5"}],
                       external_games=[{"uid": "5019", "external_game_source": {"name": "Steam"}}])
        self.mock_catalog([*crowded, farther], {
            "near_exact": [{"game": row["id"]} for row in crowded],
            "near_exact_4": [{"game": farther["id"]}],
        })
        result = fetch_upcoming_games(LOOKUPS, today=TODAY)
        self.assertEqual(len(result.next_12_months), NEAR_GAME_LIMIT)
        card = result.next_12_months[-1]
        self.assertEqual(card.igdb_id, 501)
        self.assertEqual(card.steam_app_ids, (5019,))
        self.assertEqual(card.background_url, "https://images.igdb.com/igdb/image/upload/t_screenshot_big/artwork_5.jpg")
        discovery = self.query.call_args_list[0].args[1]
        self.assertEqual(discovery.count("query release_dates"), 10)
        self.assertEqual([call.args[0] for call in self.query.call_args_list], ["multiquery", "games", "games"])

    def test_popularity_candidates_use_the_same_date_rules_and_keep_two_metadata_batches(self):
        date_rows = [game(pk, release()) for pk in range(1, GAME_BATCH_SIZE + 1)]
        scored = [
            game(801, release(FUTURE)),
            game(802, release(None, precision="TBD")),
            game(803, release(PAST)),
            game(804, release(FUTURE), status="Cancelled"),
            game(805, release(FUTURE, region="japan")),
            game(806, release(date(2028, 8, 1), precision="YYYYQ3")),
            game(807),
        ]
        self.mock_catalog(date_rows + scored, {
            "near_exact": [{"game": row["id"]} for row in date_rows],
            "later_coarse_2": [{"game": 806}],
        })
        ordered_ids = (801, 802, 803, 804, 805, 806, 807, 808, 10, *range(900, 1100))
        catalog = fetch_upcoming_games(LOOKUPS, today=TODAY, popular_ids=ordered_ids)
        self.assertTrue(catalog.complete)
        self.assertEqual(len(catalog.next_12_months), NEAR_GAME_LIMIT)
        self.assertIn(801, {item.igdb_id for item in catalog.next_12_months})
        self.assertFalse({802, 803, 804, 805, 807} & {item.igdb_id for item in catalog.next_12_months})
        self.assertEqual([item.igdb_id for item in catalog.later], [806])
        self.assertEqual(self.query.call_count, 3)
        requested = ",".join(call.args[1].split("where id = (")[1].split(")")[0]
                             for call in self.query.call_args_list[1:]).split(",")
        self.assertEqual(len(requested), len(set(requested)))
        self.assertEqual(set(map(int, requested)) & set(range(900, 1100)), set(ordered_ids[:POPULAR_CANDIDATE_LIMIT]) & set(range(900, 1100)))

    def test_steam_references_require_valid_urls_and_report_app_ids_shared_by_editions(self):
        first = game(1, release(), websites=[{"url": "https://store.steampowered.com/app/123/Game/?utm_source=igdb"}])
        second = game(
            2, release(), game_type="Remake",
            external_games=[{"uid": "123", "external_game_source": {"name": "Steam"}}],
        )
        other = game(
            3, release(),
            websites=[{"url": "https://store.steampowered.com.invalid/app/123/"},
                      {"url": "https://store.steampowered.com@outside.invalid/app/234/"},
                      {"url": "https://store.steampowered.com/sub/456/"},
                      {"url": "https://store.steampowered.com/app/4294967296/"}],
            external_games=[{"uid": "123", "external_game_source": {"name": "Other"}}],
        )
        catalog = self.catalog(first, second, other)
        self.assertEqual([item.steam_app_ids for item in catalog.next_12_months], [(123,), (123,), ()])
        self.assertEqual(catalog.shared_steam_ids, {123})
    def test_reports_release_and_metadata_limits_and_reserves_both_horizons(self):
        lanes = {
            "near_exact": [{"game": 1}] * RELEASE_QUERY_LIMIT,
            "near_coarse": [{"game": game_id} for game_id in range(2, 2 + RELEASE_QUERY_LIMIT)],
            "later_exact": [{"game": game_id} for game_id in range(501, 501 + RELEASE_QUERY_LIMIT)],
            "later_coarse": [],
        }
        known_rows = [game(1, release()), game(2, release(date(2026, 12, 1), precision="YYYYMM")),
                      game(501, release(date(2027, 12, 4)))]
        self.mock_catalog(known_rows, lanes)
        result = fetch_upcoming_games(LOOKUPS, today=TODAY)
        self.assertEqual({item.igdb_id for item in result.next_12_months}, {1, 2})
        self.assertEqual([item.igdb_id for item in result.later], [501])
        self.assertEqual(result.limited_sources, ("near_exact", "near_coarse", "later_exact", "metadata"))
        self.assertEqual(self.query.call_count, 1 + GAME_BATCH_COUNT)
        requested = ",".join(call.args[1].split("where id = (")[1].split(")")[0]
                             for call in self.query.call_args_list[1:]).split(",")
        self.assertEqual(len(requested), len(set(requested)))
        self.assertEqual(len(requested), GAME_BATCH_COUNT * GAME_BATCH_SIZE)

    def test_empty_discovery_uses_no_metadata_requests(self):
        result = self.catalog()
        self.assertEqual((result.next_12_months, result.later), ((), ()))
        self.assertFalse(result.limited)
        self.query.assert_called_once()

    def test_stops_on_429_without_retrying_or_requesting_metadata(self):
        response = Response()
        response.status_code = 429
        response.headers["Retry-After"] = "60"
        self.query.side_effect = HTTPError(response=response)
        with self.assertRaises(HTTPError) as error:
            fetch_upcoming_games(LOOKUPS, today=TODAY)
        self.assertEqual(error.exception.response.headers["Retry-After"], "60")
        self.query.assert_called_once()
